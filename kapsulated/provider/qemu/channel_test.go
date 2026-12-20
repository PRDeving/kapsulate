package qemu

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"

	channel "github.com/PRDeving/kapsulate/pkg/nodegateway"
)

func TestConsoleRetention(t *testing.T) {
	m := machine{}
	m.Dir = t.TempDir()
	path := m.path("console.log")
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR|os.O_APPEND, 0600)
	must(t, err)
	defer f.Close()
	must(t, f.Truncate(maxConsoleSize))
	must(t, m.trimConsole())
	info, err := f.Stat()
	must(t, err)
	archive, err := os.Stat(path + ".1")
	must(t, err)
	if info.Size() != 0 || archive.Size() != consoleTailSize {
		t.Fatal("console size limit not enforced")
	}
	_, err = f.WriteString("continued\n")
	must(t, err)
	b, err := os.ReadFile(path)
	must(t, err)
	if string(b) != "continued\n" {
		t.Fatal(string(b))
	}
	must(t, os.Remove(path))
	must(t, os.Symlink("/dev/null", path))
	if m.trimConsole() == nil {
		t.Fatal("followed console symlink")
	}
}

func TestChannelProvisioning(t *testing.T) {
	nic := userNetwork("example")
	if strings.Contains(nic, "hostfwd") || strings.Count(nic, "guestfwd=") != 1 {
		t.Fatal("SSH forwarded before grant")
	}
	for _, option := range []string{"restrict=on", "id=control", "guestfwd=tcp:" + channelAddress + "-cmd:./kapsulated grpc example"} {
		if !strings.Contains(nic, option) {
			t.Error(nic)
		}
	}
	if _, err := channelSocket("../host.sock"); err == nil {
		t.Fatal("unsafe socket name")
	}
}

func TestIsolatedChannelSockets(t *testing.T) {
	roots := map[string]*x509.CertPool{}
	start := func() (string, string) {
		var m machine
		var b [16]byte
		_, err := rand.Read(b[:])
		must(t, err)
		m.UUID = fmt.Sprintf("%x-%x-4000-8000-%x", b[:4], b[4:6], b[10:])
		path, err := channelSocket(m.UUID)
		must(t, err)
		dir := t.TempDir()
		cert, _, err := channel.Create(dir, m.UUID, guestGateway)
		must(t, err)
		roots[path] = x509.NewCertPool()
		roots[path].AppendCertsFromPEM(cert)
		host, err := channel.Open(dir, m.UUID)
		must(t, err)
		server := grpc.NewServer(grpc.Creds(credentials.NewTLS(&tls.Config{Certificates: host.TLS().Certificates})))
		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan error, 1)
		go func() {
			defer server.Stop()
			done <- m.ServeChannel(ctx, server)
		}()
		t.Cleanup(func() {
			cancel()
			if err := <-done; !errors.Is(err, context.Canceled) {
				t.Error(err)
			}
			if _, err := os.Lstat(path); !os.IsNotExist(err) {
				t.Error("socket left behind")
			}
		})
		for i := 0; i < 100; i++ {
			if _, err := os.Stat(path); err == nil {
				return path, m.UUID
			}
			time.Sleep(10 * time.Millisecond)
		}
		t.Fatal("missing gRPC listener")
		return "", ""
	}
	a, _ := start()
	b, _ := start()
	for _, tc := range []struct{ path, pin string }{{a, a}, {b, b}, {a, b}, {b, a}} {
		conn, err := tls.DialWithDialer(&net.Dialer{Timeout: time.Second}, "unix", tc.path, &tls.Config{RootCAs: roots[tc.pin], ServerName: guestGateway, NextProtos: []string{"h2"}})
		if conn != nil {
			conn.Close()
		}
		if (err == nil) != (tc.path == tc.pin) {
			t.Fatal("node certificate or socket mismatch", err)
		}
	}
}
