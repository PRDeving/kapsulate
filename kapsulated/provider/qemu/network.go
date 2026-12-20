package qemu

import (
	"encoding/binary"
	"fmt"
	"net"
	"net/netip"
	"os"
	"os/exec"

	"golang.org/x/net/bpf"
	"golang.org/x/sys/unix"
)

const controlMAC = "52:54:00:12:34:56"
const internetMAC = "52:54:00:12:34:57"

// NoCloud network-config v2. Each VM has its own two user-mode networks.
// Only the Internet NIC owns a default route and a DNS server.
const networkConfig = `version: 2
ethernets:
  control:
    match:
      macaddress: "` + controlMAC + `"
    addresses: [10.0.2.15/24]
  internet:
    optional: true
    match:
      macaddress: "` + internetMAC + `"
    addresses: [10.0.3.15/24]
    routes:
      - to: default
        via: 10.0.3.2
    nameservers:
      addresses: [10.0.3.3]
`

// A datagram contains one Ethernet frame. Only the NAT side of the socket
// pair receives a filter. The guest cannot change it, even as root.
func outboundFilter(local []netip.Prefix) ([]unix.SockFilter, error) {
	allow, drop := bpf.RetConstant{Val: 0xffffffff}, bpf.RetConstant{}
	load := func(off uint32, size int) bpf.LoadAbsolute { return bpf.LoadAbsolute{Off: off, Size: size} }
	equal := func(v uint32) bpf.JumpIf { return bpf.JumpIf{Cond: bpf.JumpEqual, Val: v, SkipFalse: 1} }
	ip := func(s string) uint32 {
		a := netip.MustParseAddr(s).As4()
		return binary.BigEndian.Uint32(a[:])
	}
	const header = 14
	const dst = header + 16
	// SLIRP maps its gateway to host loopback. The only internal IP
	// exception is DNS to the virtual resolver, never another port on it.
	dns := []bpf.Instruction{
		load(header, 1), bpf.JumpIf{Cond: bpf.JumpEqual, Val: 0x45, SkipTrue: 1}, drop, // no options
		load(header+6, 2), bpf.JumpIf{Cond: bpf.JumpBitsSet, Val: 0x3fff, SkipFalse: 1}, drop,
		load(header+9, 1), bpf.JumpIf{Cond: bpf.JumpEqual, Val: unix.IPPROTO_TCP, SkipTrue: 2},
		bpf.JumpIf{Cond: bpf.JumpEqual, Val: unix.IPPROTO_UDP, SkipTrue: 1}, drop,
		load(header+22, 2), equal(53), allow, drop,
	}
	program := []bpf.Instruction{
		load(12, 2), equal(unix.ETH_P_ARP), allow,
		bpf.JumpIf{Cond: bpf.JumpEqual, Val: unix.ETH_P_IP, SkipTrue: 1}, drop,
		load(header+12, 4), bpf.JumpIf{Cond: bpf.JumpEqual, Val: ip("10.0.3.15"), SkipTrue: 1}, drop,
		load(dst, 4), bpf.JumpIf{Cond: bpf.JumpEqual, Val: ip("10.0.3.3"), SkipFalse: uint8(len(dns))},
	}
	program = append(program, dns...)
	// No transport or port policy on public addresses. Block special-use
	// ranges (including cloud metadata), and directly connected host subnets.
	for _, cidr := range []string{
		"0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
		"168.63.129.16/32", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
		"192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15",
		"198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/3",
	} {
		local = append(local, netip.MustParsePrefix(cidr))
	}
	for _, prefix := range local {
		if !prefix.Addr().Is4() {
			continue
		}
		addr := prefix.Masked().Addr().As4()
		mask := ^uint32(0) << (32 - prefix.Bits())
		program = append(program, load(dst, 4), bpf.ALUOpConstant{Op: bpf.ALUOpAnd, Val: mask}, equal(binary.BigEndian.Uint32(addr[:])), drop)
	}
	raw, err := bpf.Assemble(append(program, allow))
	if err != nil {
		return nil, err
	}
	if len(raw) > unix.BPF_MAXINSNS {
		return nil, fmt.Errorf("too many local networks for the outbound filter")
	}
	filter := make([]unix.SockFilter, len(raw))
	for i, ins := range raw {
		filter[i] = unix.SockFilter{Code: ins.Op, Jt: ins.Jt, Jf: ins.Jf, K: ins.K}
	}
	return filter, nil
}

func internetLink() ([]*os.File, error) {
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		return nil, err
	}
	var local []netip.Prefix
	for _, a := range addrs {
		prefix, err := netip.ParsePrefix(a.String())
		if err != nil {
			return nil, err
		}
		local = append(local, prefix)
	}
	filter, err := outboundFilter(local)
	if err != nil {
		return nil, err
	}
	pair, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_DGRAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	prog := unix.SockFprog{Len: uint16(len(filter)), Filter: &filter[0]}
	err = unix.SetsockoptSockFprog(pair[1], unix.SOL_SOCKET, unix.SO_ATTACH_FILTER, &prog)
	if err == nil {
		err = unix.SetsockoptInt(pair[1], unix.SOL_SOCKET, unix.SO_LOCK_FILTER, 1)
	}
	if err != nil {
		unix.Close(pair[0])
		unix.Close(pair[1])
		return nil, err
	}
	return []*os.File{os.NewFile(uintptr(pair[0]), "guest"), os.NewFile(uintptr(pair[1]), "filtered")}, nil
}

// The uplink has no direct connection to the NIC. Both endpoints live
// inside QEMU and survive a daemon restart. Never start without the filter.
func addInternet(cmd *exec.Cmd) error {
	link, err := internetLink()
	if err != nil {
		return fmt.Errorf("could not isolate outbound internet access: %w", err)
	}
	fd := 3 + len(cmd.ExtraFiles)
	cmd.ExtraFiles = append(cmd.ExtraFiles, link...)
	cmd.Args = append(cmd.Args,
		"-netdev", fmt.Sprintf("socket,id=internet,fd=%d", fd),
		"-device", "virtio-net-pci,netdev=internet,mac="+internetMAC,
		"-netdev", fmt.Sprintf("socket,id=filtered,fd=%d", fd+1),
		"-netdev", "user,id=nat,net=10.0.3.0/24,ipv6=off",
		"-netdev", "hubport,id=fromguest,hubid=1,netdev=filtered",
		"-netdev", "hubport,id=tointernet,hubid=1,netdev=nat")
	return nil
}
