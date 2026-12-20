package qemu

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	channel "github.com/PRDeving/kapsulate/pkg/nodegateway"
)

// No login key or client configuration is provisioned with the machine.
// Keep each OpenSSH identity in a private tmpfs directory for at most 30 s.
func sessionKey(ctx context.Context, dir string) ([]byte, error) {
	path := filepath.Join(dir, "identity")
	if err := exec.CommandContext(ctx, "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "kapsulate", "-f", path).Run(); err != nil {
		return nil, fmt.Errorf("temporary SSH key: %w", err)
	}
	data, err := os.ReadFile(path + ".pub")
	if err != nil {
		return nil, err
	}
	line := strings.TrimSuffix(strings.TrimSpace(string(data)), " kapsulate")
	public := channel.ParseSSHKey(line)
	if public == nil {
		return nil, errors.New("invalid temporary SSH key")
	}
	return public, nil
}

func (m machine) SSH(ctx context.Context, authorize provider.AuthorizeSSH, in io.Reader, out, stderr io.Writer) error {
	return m.ssh(ctx, authorize, in, out, stderr)
}

func (m machine) ssh(ctx context.Context, authorize provider.AuthorizeSSH, in io.Reader, out, stderr io.Writer, command ...string) error {
	dir, err := os.MkdirTemp("/dev/shm", "kapsulate-ssh-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	public, err := sessionKey(ctx, dir)
	if err != nil {
		return err
	}
	serverKey, err := authorize(public)
	if err != nil {
		return err
	}
	known := filepath.Join(dir, "known_hosts")
	if err := os.WriteFile(known, []byte("kapsulate "+serverKey+"\n"), 0600); err != nil {
		return err
	}

	// Expose the guest only on loopback and only after its signed ready event.
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	port := strconv.Itoa(listener.Addr().(*net.TCPAddr).Port)
	listener.Close()
	rule := "tcp:127.0.0.1:" + port
	if state, err := m.qmp("hostfwd_add control " + rule + "-:22"); err != nil {
		return err
	} else if state == "stopped" {
		return errors.New("node stopped")
	}
	cleanup := sync.OnceFunc(func() {
		os.RemoveAll(dir)
		if _, err := m.qmp("hostfwd_remove control " + rule); err != nil {
			fmt.Fprintln(stderr, "Remove SSH port:", err)
		}
	})
	defer cleanup()
	timer := time.AfterFunc(30*time.Second, cleanup)
	defer timer.Stop()
	cmd := exec.CommandContext(ctx, "ssh", "-F", "/dev/null", "-p", port, "-i", filepath.Join(dir, "identity"),
		"-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "ForwardAgent=no", "-o", "BatchMode=yes",
		"-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile="+known, "-o", "HostKeyAlias=kapsulate",
		"-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=8", "kapsulate@127.0.0.1")
	cmd.Args = append(cmd.Args, command...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, stderr
	return cmd.Run()
}
