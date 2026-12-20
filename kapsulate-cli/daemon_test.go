package main

import (
	"encoding/json"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
)

func TestDaemonAvailability(t *testing.T) {
	e := local.State{Dir: t.TempDir()}
	listener, err := net.ListenUnix("unixpacket", &net.UnixAddr{Name: e.Socket(), Net: "unixpacket"})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	listener.SetUnlinkOnClose(false)
	// An existing socket alone is insufficient. Verify the only packet sent
	// to a non-responsive service is the probe, even for destructive commands.
	result := make(chan error, 1)
	go func() { result <- requestDaemon(e, local.Operation{Action: "destroy", Target: "/example"}) }()
	listener.SetDeadline(time.Now().Add(5 * time.Second))
	conn, err := listener.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	buf := make([]byte, local.MaxPacket)
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	n, err := conn.Read(buf)
	if err != nil {
		t.Fatal(err)
	}
	var first local.Operation
	if err = json.Unmarshal(buf[:n], &first); err != nil || first.Action != "ping" {
		t.Fatal(first, err)
	}
	select {
	case err := <-result:
		if err == nil || !strings.Contains(err.Error(), "not responding") {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("daemon probe did not time out")
	}
	listener.Close()
	if _, err := os.Stat(e.Socket()); err != nil {
		t.Fatal(err)
	}
	if err := requestDaemon(e, local.Operation{Action: "list"}); err == nil || !strings.Contains(err.Error(), "install.sh") {
		t.Fatal(err)
	}
}

func TestDaemonPermissionError(t *testing.T) {
	err := daemonError(local.State{}, &os.PathError{Op: "dial", Path: "host.sock", Err: os.ErrPermission})
	if !strings.Contains(err.Error(), "permission") || strings.Contains(err.Error(), "host.sock") {
		t.Fatal(err)
	}
}
