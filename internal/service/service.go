// Package service manages the per-user kapsulated process and systemd unit.
package service

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
)

type Manager struct{ local.State }

const unit = "kapsulate-host.service"

func (e Manager) marker() string { return filepath.Join(e.Dir, "host.mode") }
func (e Manager) Mode() string {
	data, _ := os.ReadFile(e.marker())
	return strings.TrimSpace(string(data))
}
func (e Manager) managed() bool { return e.Mode() == "systemd" }

func systemctl(args ...string) error {
	cmd := exec.Command("systemctl", append([]string{"--user"}, args...)...)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	return cmd.Run()
}

func unitFile() (string, error) {
	dir, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "systemd/user", unit), nil
}

func quote(value string) string {
	return strconv.Quote(strings.ReplaceAll(value, "%", "%%"))
}

func (e Manager) unitContent(exe string) string {
	// Stopping the host must leave independent QEMU processes and disks alone.
	text := "# Kapsulate " + e.Root + "\n[Unit]\nDescription=Kapsulate Host\n\n[Service]\nType=simple\nKillMode=process\nRestart=on-failure\n"
	for _, key := range []string{"KAPSULATE_HOME", "KAPSULATE_IMAGES", "KAPSULATE_RUNTIME_URL", "PATH"} {
		if value := os.Getenv(key); value != "" {
			text += "Environment=" + quote(key+"="+value) + "\n"
		}
	}
	return text + "ExecStart=:" + quote(exe) + "\n\n[Install]\nWantedBy=default.target\n"
}

func (e Manager) Install(args []string) error {
	standalone := len(args) == 1 && args[0] == "--standalone"
	if !standalone && len(args) != 0 {
		return errors.New("install.sh only accepts --standalone")
	}
	exe, err := daemonPath()
	if err != nil {
		return err
	}
	if mode := e.Mode(); mode != "" {
		if (mode == "standalone") != standalone {
			return errors.New("run kapsulate host uninstall before switching modes")
		}
		if e.managed() {
			file, err := unitFile()
			if err != nil {
				return err
			}
			current, err := os.ReadFile(file)
			if err != nil {
				return err
			}
			if !strings.HasPrefix(string(current), "# Kapsulate "+e.Root+"\n") ||
				!strings.Contains(string(current), "\nExecStart=:"+quote(exe)+"\n") {
				return errors.New("unit points to another installation. Run kapsulate host uninstall first")
			}
		}
		if err := e.Stop(); err != nil {
			return err
		}
		return e.Start()
	}
	mode := "standalone"
	if !standalone {
		file, err := unitFile()
		if err != nil {
			return err
		}
		content := e.unitContent(exe)
		if err = os.MkdirAll(filepath.Dir(file), 0700); err != nil {
			return err
		}
		f, err := os.OpenFile(file, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return err
		}
		_, err = f.WriteString(content)
		closeErr := f.Close()
		if err == nil {
			err = closeErr
		}
		if err == nil {
			err = systemctl("daemon-reload")
		}
		if err == nil {
			err = systemctl("enable", unit)
		}
		if err != nil {
			os.Remove(file)
			return fmt.Errorf("systemd installation failed (%v). Use --standalone without systemd", err)
		}
		mode = "systemd"
	}
	if err := os.WriteFile(e.marker(), []byte(mode+"\n"), 0600); err != nil {
		if mode == "systemd" {
			return errors.Join(err, e.removeUnit())
		}
		return err
	}
	if err := e.Start(); err != nil {
		return errors.Join(err, e.Uninstall())
	}
	return nil
}

func (e Manager) removeUnit() error {
	file, err := unitFile()
	if err != nil {
		return err
	}
	content, err := os.ReadFile(file)
	if err != nil {
		return err
	}
	if !strings.HasPrefix(string(content), "# Kapsulate "+e.Root+"\n") {
		return errors.New("unit belongs to another installation")
	}
	if err = systemctl("disable", "--now", unit); err != nil {
		return err
	}
	if err = os.Remove(file); err != nil {
		return err
	}
	if err = systemctl("daemon-reload"); err != nil {
		return err
	}
	return nil
}

func (e Manager) Uninstall() error {
	if e.managed() {
		if err := e.removeUnit(); err != nil {
			return err
		}
	} else if err := e.Stop(); err != nil {
		return err
	}
	if err := os.Remove(e.marker()); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}

// Both binaries are installed side by side, independently of PATH.
func daemonPath() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	path := filepath.Join(filepath.Dir(exe), "kapsulated")
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		return "", fmt.Errorf("kapsulated executable missing from %s. Run install.sh", filepath.Dir(exe))
	}
	return path, nil
}

func (e Manager) waitFor(up bool) error {
	for i := 0; i < 100; i++ {
		if up && e.Running() {
			return nil
		}
		// The listening socket closes before the last request and child exit.
		// Wait for the process lock so a subsequent start cannot race shutdown.
		if !up {
			lock, err := os.Open(filepath.Join(e.Dir, "host.lock"))
			if os.IsNotExist(err) {
				return nil
			}
			if err != nil {
				return err
			}
			err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
			lock.Close()
			if err == nil {
				return nil
			}
		}
		time.Sleep(50 * time.Millisecond)
	}
	return fmt.Errorf("kapsulated did not change state. Check %s or journalctl --user", filepath.Join(e.Dir, "host.log"))
}

func (e Manager) Start() error {
	if e.Running() {
		return nil
	}
	if e.managed() {
		if err := systemctl("start", unit); err != nil {
			return err
		}
	} else {
		exe, err := daemonPath()
		if err != nil {
			return err
		}
		log, err := os.OpenFile(filepath.Join(e.Dir, "host.log"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0600)
		if err != nil {
			return err
		}
		defer log.Close()
		cmd := exec.Command(exe)
		cmd.Dir = e.Dir
		cmd.Stdout, cmd.Stderr = log, log
		cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := cmd.Start(); err != nil {
			return err
		}
		cmd.Process.Release()
	}
	return e.waitFor(true)
}

func (e Manager) Stop() error {
	if e.managed() {
		if err := systemctl("stop", unit); err != nil {
			return err
		}
	} else if e.Running() {
		if err := e.Request(local.Operation{Action: "shutdown"}); err != nil {
			return err
		}
	}
	return e.waitFor(false)
}
