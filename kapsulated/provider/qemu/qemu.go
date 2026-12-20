package qemu

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func checkHost() error {
	if err := syscall.Access("/dev/kvm", 6); err != nil {
		return fmt.Errorf("KVM unavailable: %w", err)
	}
	for _, name := range []string{"qemu-system-x86_64", "qemu-img"} {
		if _, err := exec.LookPath(name); err != nil {
			return err
		}
	}
	return nil
}

func (m machine) Prepare(ctx context.Context, op provider.Options, out io.Writer) (err error) {
	if m.Mode == "fs" {
		if _, err := virtiofsPath(); err != nil {
			return err
		}
	}
	if op.Image == "" && m.Resources.StorageMiB < baseDiskMiB {
		return fmt.Errorf("--storage requires at least %d GiB for the runtime image", baseDiskMiB/1024)
	}
	if err = checkHost(); err != nil {
		return err
	}
	m.Base, m.SHA256, err = pinBaseWithProgress(ctx, out, op.Image, op.Progress)
	if err != nil {
		return err
	}
	if op.Progress != nil {
		op.Progress("preparing")
	}
	if err = m.checkBaseLocation(); err != nil {
		return err
	}
	if err = checkDiskSize(ctx, m.Base, m.Resources.StorageMiB); err != nil {
		return err
	}
	if err = os.Mkdir(m.path("connection"), 0700); err != nil {
		return err
	}
	if err = m.seed(ctx, out); err != nil {
		return err
	}
	if err = m.createDisk(ctx, out); err != nil {
		return err
	}
	return files.WriteJSON(m.path("qemu.json"), m.metadata)
}

func runTool(ctx context.Context, out io.Writer, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Stderr = out
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	return nil
}

func (m machine) launch(ctx context.Context) error {
	for _, file := range []string{"system.qcow2", "seed.iso"} {
		if !files.Regular(m.path(file)) {
			return fmt.Errorf("VM file missing or symlinked: %s", file)
		}
	}
	if err := files.ReadJSON(m.path("qemu.json"), &m.metadata); err != nil {
		return err
	}
	if err := m.verifyDisk(ctx); err != nil {
		return err
	}
	saved, err := m.saved()
	if err != nil {
		return err
	}
	monitor, err := m.monitor()
	if err != nil {
		return err
	}
	// Keep the Go helper available even if the user later removes the host service.
	if err = installHelper(m.path("kapsulated")); err != nil {
		return err
	}
	nic := userNetwork(m.UUID)
	machineType := "q35,accel=kvm"
	if m.Mode == "fs" {
		machineType += ",memory-backend=mem"
	}
	cmd := exec.Command("qemu-system-x86_64", "-no-user-config", "-machine", machineType, "-cpu", "host",
		"-smp", strconv.Itoa(m.Resources.CPU), "-m", strconv.Itoa(m.Resources.RAMMiB),
		"-nodefaults", "-display", "none", "-serial", "stdio", "-uuid", m.UUID, "-qmp", "unix:"+monitor+",server=on,wait=off", "-drive", "file=system.qcow2,if=virtio,format=qcow2,discard=unmap", "-drive", "file=seed.iso,format=raw,media=cdrom,readonly=on", "-nic", nic)
	// Do not run even the firmware before QMP has disabled the uplink.
	startup := "query-status"
	if saved || !m.Internet {
		cmd.Args = append(cmd.Args, "-S")
		if !saved {
			startup = bootOffline
		}
	}
	if err := addInternet(cmd); err != nil {
		return err
	}
	for _, file := range cmd.ExtraFiles {
		defer file.Close()
	}
	cmd.Dir = m.path()
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8"}
	log, err := os.OpenFile(m.path("console.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return err
	}
	defer log.Close()
	cmd.Stdout, cmd.Stderr = log, log
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	var fs *exec.Cmd
	if m.Mode == "fs" {
		socket := monitor + ".fs"
		fs, err = m.shareDirectory(ctx, socket, log)
		if err != nil {
			return err
		}
		cmd.Args = append(cmd.Args,
			"-object", fmt.Sprintf("memory-backend-memfd,id=mem,size=%dM,share=on", m.Resources.RAMMiB),
			"-chardev", "socket,id=project,path="+socket,
			"-device", "vhost-user-fs-pci,chardev=project,tag=project")
	}
	cmd.Args = append(cmd.Args, "-device", "virtio-balloon-pci,free-page-reporting=on")
	if err = cmd.Start(); err != nil {
		if fs != nil {
			fs.Process.Kill()
		}
		return err
	}
	done := make(chan struct{})
	go func() {
		cmd.Wait()
		if fs != nil {
			// Normally virtiofsd exits when QEMU disconnects. Also cover a
			// launch failure before QEMU connected to the socket.
			fs.Process.Kill()
		}
		close(done)
	}()
	for i := 0; i < 100; i++ {
		select {
		case <-done:
			return fmt.Errorf("QEMU exited. See %s", log.Name())
		case <-time.After(100 * time.Millisecond):
		}
		state, err := m.qmp(startup)
		if err == nil && saved && state != "stopped" {
			err = m.resume()
		}
		if err != nil {
			cmd.Process.Kill()
			<-done
			return err
		}
		if state != "stopped" {
			return nil
		}
	}
	cmd.Process.Kill()
	<-done
	return fmt.Errorf("QEMU did not respond. See %s", log.Name())
}

func (m machine) Start(ctx context.Context, out io.Writer) error {
	if !files.Directory(m.path("connection")) {
		return errors.New("invalid VM connection")
	}
	if err := checkHost(); err != nil {
		return err
	}
	status, err := m.qmp("query-status")
	if err != nil {
		return err
	}
	if status == "stopped" {
		return m.launch(ctx)
	}
	if status == "paused" {
		// A daemon may have exited after savevm or while loading under -S.
		saved, err := m.saved()
		if err != nil {
			return err
		}
		if saved {
			return m.resume()
		}
	}
	if status != "running" {
		return errors.New("VM is not running")
	}
	return nil
}

// SLIRP invokes the host helper for each gRPC connection.
func installHelper(path string) error {
	self, err := os.Open("/proc/self/exe")
	if err != nil {
		return err
	}
	defer self.Close()
	dst, err := os.CreateTemp(filepath.Dir(path), ".helper-")
	if err != nil {
		return err
	}
	defer os.Remove(dst.Name())
	_, err = io.Copy(dst, self)
	closeErr := dst.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	if err = os.Chmod(dst.Name(), 0700); err != nil {
		return err
	}
	return os.Rename(dst.Name(), path)
}
