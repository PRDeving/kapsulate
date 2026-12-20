package qemu

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"time"

	"google.golang.org/grpc"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

// QEMU selects the socket independently of the signed UUID in the request.
const guestGateway = "10.0.2.100"
const channelAddress = guestGateway + ":4317"

func userNetwork(id string) string {
	return fmt.Sprintf("user,id=control,model=virtio-net-pci,mac=%s,ipv6=off,restrict=on,"+
		"guestfwd=tcp:%s-cmd:./kapsulated grpc %s", controlMAC, channelAddress, id)
}

func channelSocket(id string) (string, error) {
	if !hostspec.IsUUID(id) {
		return "", errors.New("Invalid node UUID")
	}
	var m machine
	m.UUID = id
	path, err := m.monitor()
	return path + ".grpc", err
}

// ForwardChannel runs under QEMU, outside the guest. The only reachable
// destination is the node's channel socket, never the daemon's CLI socket.
func ForwardChannel(id string) error {
	path, err := channelSocket(id)
	if err != nil {
		return err
	}
	conn, err := net.DialTimeout("unix", path, time.Second)
	if err != nil {
		return err
	}
	defer conn.Close()
	go func() {
		io.Copy(conn, os.Stdin)
		conn.(*net.UnixConn).CloseWrite()
	}()
	_, err = io.Copy(os.Stdout, conn)
	return err
}

func (m machine) ServeChannel(ctx context.Context, server *grpc.Server) error {
	path, err := channelSocket(m.UUID)
	if err != nil {
		return err
	}
	// A killed daemon can leave a stale socket in the private QMP directory.
	if info, err := os.Lstat(path); err == nil {
		if info.Mode()&os.ModeSocket == 0 {
			return errors.New("invalid gRPC socket")
		}
		if err := os.Remove(path); err != nil {
			return err
		}
	} else if !os.IsNotExist(err) {
		return err
	}
	listener, err := net.Listen("unix", path)
	if err != nil {
		return err
	}
	defer listener.Close()
	done := make(chan error, 1)
	go func() { done <- server.Serve(listener) }()
	check := time.NewTicker(15 * time.Second)
	defer check.Stop()
	// This listener now starts before disk verification and QEMU launch.
	// A missing monitor during that interval does not imply a shutdown.
	startupDeadline := time.Now().Add(5 * time.Minute)
	seenRunning := false
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case err := <-done:
			return err
		case <-check.C:
			if state, err := m.Status(); err == nil {
				if state != "stopped" {
					seenRunning = true
				} else if seenRunning || time.Now().After(startupDeadline) {
					return nil
				}
			}
			if err := m.trimConsole(); err != nil && !os.IsNotExist(err) {
				fmt.Fprintln(os.Stderr, "Console", m.UUID, err)
			}
		}
	}
}
