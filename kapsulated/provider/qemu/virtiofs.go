package qemu

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"

	files "github.com/PRDeving/kapsulate/pkg/state"
)

// cloud-init creates this account before the first mount.
const guestUID = 2000

func virtiofsPath() (string, error) {
	for _, path := range []string{"virtiofsd", "/usr/libexec/virtiofsd", "/usr/lib/qemu/virtiofsd"} {
		if exe, err := exec.LookPath(path); err == nil {
			return exe, nil
		}
	}
	return "", errors.New("--fs requires virtiofsd on the host")
}

func (m machine) shareDirectory(ctx context.Context, socket string, log *os.File) (*exec.Cmd, error) {
	if os.Geteuid() == 0 {
		return nil, errors.New("run kapsulated as your regular user to share directories")
	}
	source, err := filepath.EvalSymlinks(m.Source)
	if err != nil || source != m.Source || !files.Directory(source) {
		return nil, errors.New("shared directory disappeared or changed location")
	}
	exe, err := virtiofsPath()
	if err != nil {
		return nil, err
	}
	if err := os.Remove(socket); err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	// The rootless namespace maps only the calling user. File creation by
	// the VM (including Docker) must use that identity on the host.
	cmd := exec.Command(exe, "--shared-dir", source, "--socket-path", socket,
		"--sandbox", "namespace", "--cache", "auto",
		"--translate-uid", fmt.Sprintf("squash-guest:0:%d:4294967295", os.Getuid()),
		"--translate-uid", fmt.Sprintf("host:%d:%d:1", os.Getuid(), guestUID),
		"--translate-gid", fmt.Sprintf("squash-guest:0:%d:4294967295", os.Getgid()))
	cmd.Dir = m.path()
	cmd.Stderr, cmd.Stdout = log, log
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err = cmd.Start(); err != nil {
		return nil, err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	for i := 0; i < 250; i++ {
		select {
		case err := <-done:
			return nil, fmt.Errorf("virtiofsd exited (%v). See %s", err, log.Name())
		case <-ctx.Done():
			cmd.Process.Kill()
			return nil, ctx.Err()
		case <-time.After(20 * time.Millisecond):
			if info, err := os.Lstat(socket); err == nil && info.Mode()&os.ModeSocket != 0 {
				return cmd, nil
			}
		}
	}
	cmd.Process.Kill()
	return nil, fmt.Errorf("virtiofsd did not create the socket. See %s", log.Name())
}
