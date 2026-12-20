package main

import (
	"net"
	"testing"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

func TestTunnelRegistryRejectsUnsolicitedConnectionsAndRetainsHostListener(t *testing.T) {
	var set tunnelSet
	listener, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	port := listener.Addr().(*net.TCPAddr).Port
	listener.Close()
	tunnel, err := listenForward(forwardSpec{PortMapping: local.PortMapping{Local: port, Remote: 3000}})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		select {
		case <-tunnel.done:
		default:
			tunnel.close()
		}
	})
	b, err := set.reserve(tunnel, func() {})
	if err != nil {
		t.Fatal(err)
	}
	defer set.shutdown()
	addr := tunnel.listener.Addr().(*net.TCPAddr)
	if !addr.IP.IsLoopback() {
		t.Fatal(addr)
	}
	for _, first := range []*rpc.Frame{
		{Ref: hostspec.NewUUID(), Payload: &rpc.Frame_Bind{Bind: true}},
		{Ref: b.id, Payload: &rpc.Frame_Attach{Attach: hostspec.NewUUID()}},
	} {
		if status.Code(set.connect(first, nil, nil)) != codes.PermissionDenied {
			t.Fatal("unexpected registration")
		}
	}
	set.shutdown()
	if len(set.ports) != 0 {
		t.Fatal("guest bindings not revoked")
	}
	if _, err := set.reserve(tunnel, func() {}); err == nil {
		t.Fatal("closed registry accepted forwarding")
	}
	if test, err := net.ListenTCP("tcp4", addr); err == nil {
		test.Close()
		t.Fatal("lost listener with guest session")
	}
	tunnel.close()
	listener, err = net.ListenTCP("tcp4", addr)
	if err != nil {
		t.Fatal(err)
	}
	listener.Close()
}
