package qemu

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	files "github.com/PRDeving/kapsulate/pkg/state"
)

func (m machine) monitor() (string, error) {
	dir := fmt.Sprintf("/tmp/kapsulate-qmp-%d", os.Getuid())
	if err := files.PrivateDir(dir); err != nil {
		return "", err
	}
	return filepath.Join(dir, m.UUID), nil
}

const (
	internetOn  = "internet-on"
	internetOff = "internet-off"
	bootOffline = "boot-offline"
)

func (m machine) SetInternet(enabled bool) error {
	action := internetOff
	if enabled {
		action = internetOn
	}
	state, err := m.qmp(action)
	if state == "stopped" {
		return errors.New("node stopped during the network change")
	}
	return err
}

func (m machine) dialMonitor(timeout time.Duration) (net.Conn, error) {
	path, err := m.monitor()
	if err != nil {
		return nil, err
	}
	conn, err := net.DialTimeout("unix", path, 4*time.Second)
	if os.IsNotExist(err) || errors.Is(err, syscall.ENOENT) || errors.Is(err, syscall.ECONNREFUSED) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	conn.SetDeadline(time.Now().Add(timeout))
	return conn, nil
}

func (m machine) qmp(action string) (string, error) {
	conn, err := m.dialMonitor(4 * time.Second)
	if err != nil || conn == nil {
		return "stopped", err
	}
	defer conn.Close()
	return qmpCommand(conn, m.UUID, action)
}

type qmpError struct {
	command, description string
}

func (e *qmpError) Error() string {
	return fmt.Sprintf("QMP rejected %s: %s", e.command, e.description)
}

type monitorClient struct {
	enc *json.Encoder
	dec *json.Decoder
}

// Ignore asynchronous events and verify identity before issuing lifecycle commands.
func connectMonitor(conn io.ReadWriter, id string) (*monitorClient, error) {
	c := &monitorClient{json.NewEncoder(conn), json.NewDecoder(io.LimitReader(conn, 256<<10))}
	var hello struct{ QMP json.RawMessage }
	if err := c.dec.Decode(&hello); err != nil {
		return nil, fmt.Errorf("reading the QMP monitor: %w", err)
	}
	if len(hello.QMP) == 0 {
		return nil, errors.New("invalid QMP monitor")
	}
	if _, err := c.execute("qmp_capabilities", nil); err != nil {
		return nil, err
	}
	raw, err := c.execute("query-uuid", nil)
	if err != nil {
		return nil, err
	}
	var identity struct{ UUID string }
	if json.Unmarshal(raw, &identity) != nil || !strings.EqualFold(identity.UUID, id) {
		return nil, errors.New("the running VM belongs to another Kapsulate node")
	}
	return c, nil
}

func (c *monitorClient) execute(command string, args map[string]any) (json.RawMessage, error) {
	request := map[string]any{"execute": command}
	if args != nil {
		request["arguments"] = args
	}
	if err := c.enc.Encode(request); err != nil {
		return nil, err
	}
	for {
		var msg struct {
			Event  string
			Return json.RawMessage
			Error  struct{ Desc string }
		}
		if err := c.dec.Decode(&msg); err != nil {
			return nil, err
		}
		if msg.Event != "" {
			continue
		}
		if len(msg.Return) == 0 {
			return nil, &qmpError{command, msg.Error.Desc}
		}
		return msg.Return, nil
	}
}

func (c *monitorClient) human(action string) error {
	raw, err := c.execute("human-monitor-command", map[string]any{"command-line": action})
	if err != nil {
		return err
	}
	var reply string
	if err := json.Unmarshal(raw, &reply); err != nil {
		return err
	}
	reply = strings.TrimSpace(reply)
	if reply != "" && !(strings.HasPrefix(action, "hostfwd_remove ") && strings.HasSuffix(reply, " removed")) {
		return fmt.Errorf("QEMU %s: %s", action, reply)
	}
	return nil
}

func (c *monitorClient) setInternet(up bool) error {
	_, err := c.execute("set_link", map[string]any{"name": "internet", "up": up})
	return err
}

func qmpCommand(conn io.ReadWriter, id, action string) (string, error) {
	c, err := connectMonitor(conn, id)
	if err != nil {
		return "", err
	}
	if action == internetOn || action == internetOff || action == bootOffline {
		if err := c.setInternet(action == internetOn); err != nil {
			return "", err
		}
		if action == bootOffline {
			_, err = c.execute("cont", nil)
		}
		return "", err
	}
	if strings.HasPrefix(action, "hostfwd_add ") || strings.HasPrefix(action, "hostfwd_remove ") {
		return "", c.human(action)
	}
	raw, err := c.execute(action, nil)
	if err != nil {
		return "", err
	}
	if action == "cont" {
		return "running", nil
	}
	if action == "system_powerdown" {
		return "stopping", nil
	}
	var status struct{ Running bool }
	if err := json.Unmarshal(raw, &status); err != nil {
		return "", err
	}
	if status.Running {
		return "running", nil
	}
	return "paused", nil
}

// A closing QMP connection can race a status query during shutdown. Only a
// subsequent check can confirm the VM is gone. Never retry a UUID mismatch.
func waitStopped(ctx context.Context, status func() (string, error), interval time.Duration) error {
	for {
		select {
		case <-ctx.Done():
			return errors.New("shutdown unconfirmed, preserving disk")
		case <-time.After(interval):
		}
		state, err := status()
		if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) ||
			errors.Is(err, syscall.ECONNRESET) || errors.Is(err, syscall.EPIPE) {
			continue
		}
		if err != nil {
			return err
		}
		if state == "stopped" {
			return nil
		}
	}
}

func (m machine) Stop(ctx context.Context) error {
	state, err := m.qmp("system_powerdown")
	if err != nil {
		return err
	}
	if state != "stopped" {
		ctx, cancel := context.WithTimeout(ctx, 90*time.Second)
		defer cancel()
		if err := waitStopped(ctx, m.Status, 500*time.Millisecond); err != nil {
			return err
		}
	}
	if m.Mode == "fs" {
		monitor, err := m.monitor()
		if err != nil {
			return err
		}
		for _, path := range []string{monitor + ".fs", monitor + ".fs.pid"} {
			if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
				return err
			}
		}
	}
	return nil
}
