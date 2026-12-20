package qemu

import (
	"encoding/binary"
	"errors"
	"net/netip"
	"os/exec"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

func frame(dst string, protocol byte, port uint16) []byte {
	packet := make([]byte, 64)
	binary.BigEndian.PutUint16(packet[12:], unix.ETH_P_IP)
	packet[14] = 0x45
	packet[23] = protocol
	copy(packet[26:], []byte{10, 0, 3, 15})
	copy(packet[30:], netip.MustParseAddr(dst).AsSlice())
	binary.BigEndian.PutUint16(packet[36:], port)
	return packet
}

// Exercise the installed kernel filter, not a second implementation of its rules.
func TestGuestInternet(t *testing.T) {
	cmd := exec.Command("qemu-system-x86_64")
	must(t, addInternet(cmd))
	for _, f := range cmd.ExtraFiles {
		defer f.Close()
	}
	args := strings.Join(cmd.Args, " ")
	if !strings.Contains(args, "netdev=internet,mac="+internetMAC) || strings.Contains(args, "-device virtio-net-pci,netdev=nat") || strings.Contains(args, "hostfwd") {
		t.Fatal(args)
	}
	guest, nat := int(cmd.ExtraFiles[0].Fd()), int(cmd.ExtraFiles[1].Fd())
	locked, err := unix.GetsockoptInt(nat, unix.SOL_SOCKET, unix.SO_LOCK_FILTER)
	must(t, err)
	if locked != 1 {
		t.Fatal("unlocked filter")
	}
	check := func(packet []byte, allowed bool) {
		t.Helper()
		must(t, unix.Send(guest, packet, unix.MSG_DONTWAIT))
		n, _, err := unix.Recvfrom(nat, make([]byte, 128), unix.MSG_DONTWAIT)
		if allowed && (err != nil || n != len(packet)) || !allowed && !errors.Is(err, unix.EAGAIN) {
			t.Fatalf("packet %x allowed=%v received=%d err=%v", packet, allowed, n, err)
		}
	}
	for _, proto := range []byte{unix.IPPROTO_TCP, unix.IPPROTO_UDP} {
		for _, port := range []uint16{22, 53, 80, 443, 5432, 65535} {
			check(frame("1.1.1.1", proto, port), true)
			check(frame("10.0.3.3", proto, port), port == 53)
		}
		for _, ip := range []string{"0.0.0.0", "10.0.2.100", "10.0.3.2", "100.64.0.1", "127.0.0.1", "168.63.129.16", "169.254.169.254", "172.16.0.1", "192.0.2.1", "192.168.0.1", "198.18.0.1", "224.0.0.1", "255.255.255.255"} {
			check(frame(ip, proto, 443), false)
		}
	}
	check(frame("10.0.3.3", unix.IPPROTO_ICMP, 53), false)
	for _, off := range []int{14, 20, 21, 26} {
		pkt := frame("10.0.3.3", unix.IPPROTO_UDP, 53)
		pkt[off]++
		check(pkt, false)
	}
	arp := make([]byte, 42)
	binary.BigEndian.PutUint16(arp[12:], unix.ETH_P_ARP)
	check(arp, true)
	binary.BigEndian.PutUint16(arp[12:], unix.ETH_P_IPV6)
	check(arp, false)
	check(arp[:10], false)
}
