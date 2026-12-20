package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider/qemu"
)

func (h *host) handle(ctx context.Context, c *net.UnixConn, stop context.CancelFunc) error {
	c.SetReadDeadline(time.Now().Add(5 * time.Second))
	buf, control := make([]byte, local.MaxPacket), make([]byte, syscall.CmsgSpace(3*4))
	n, oob, flags, _, err := c.ReadMsgUnix(buf, control)
	if err != nil {
		return err
	}
	messages, err := syscall.ParseSocketControlMessage(control[:oob])
	if err != nil {
		return err
	}
	var files []*os.File
	for _, msg := range messages {
		fds, err := syscall.ParseUnixRights(&msg)
		if err != nil {
			return err
		}
		for _, fd := range fds {
			f := os.NewFile(uintptr(fd), "client")
			defer f.Close()
			files = append(files, f)
		}
	}
	var op local.Operation
	decoder := json.NewDecoder(bytes.NewReader(buf[:n]))
	decoder.DisallowUnknownFields()
	if flags&(syscall.MSG_TRUNC|syscall.MSG_CTRUNC) != 0 || !json.Valid(buf[:n]) || decoder.Decode(&op) != nil {
		return errors.New("invalid request")
	}
	if err := op.ReadMessage(c); err != nil {
		return err
	}
	switch op.Action {
	case "ping":
		return nil
	case "shutdown":
		stop()
		return nil
	}
	if len(files) != 3 {
		return errors.New("request not allowed")
	}
	if op.Action == "logs" && op.Follow || op.Action == "host-register" {
		// A terminal interrupt closes the CLI socket even with an idle console.
		watch, cancel := context.WithCancel(ctx)
		defer cancel()
		if err := c.SetReadDeadline(time.Time{}); err != nil {
			return err
		}
		go func() {
			var b [1]byte
			c.Read(b[:])
			cancel()
		}()
		ctx = watch
	}
	if op.Action == "host-register" {
		return h.pair(ctx, op, files[1], func(code string) error {
			_, err := c.Write([]byte("device " + code))
			return err
		})
	}
	return h.execute(ctx, op, files)
}

// Serve runs kapsulated in the foreground until stopped by the CLI or systemd.
func Serve() error {
	e, err := local.Open()
	if err != nil {
		return err
	}
	lock, err := os.OpenFile(filepath.Join(e.Dir, "host.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return fmt.Errorf("kapsulated is already running: %w", err)
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	root, err := filepath.EvalSymlinks(e.Root)
	if err != nil {
		return err
	}
	h := newHost(root, qemu.Provider{})
	if err := h.restoreCreations(); err != nil {
		return err
	}
	h.power.ctx = ctx
	h.channels.powerChanged = h.power.notify
	h.channels.journalChanged = make(chan struct{}, 1)
	var wg sync.WaitGroup
	wg.Add(1)
	go func() { defer wg.Done(); h.restoreChannels(ctx) }()
	wg.Add(1)
	go func() { defer wg.Done(); h.syncHost(ctx) }()
	defer func() {
		cancel()
		wg.Wait()
		h.creations.wg.Wait()
		h.forwards.shutdown()
		h.power.wg.Wait()
		h.channels.wg.Wait()
	}()
	path := e.Socket()
	if info, err := os.Lstat(path); err == nil {
		if info.Mode()&os.ModeSocket == 0 {
			return fmt.Errorf("%s is not a socket", path)
		}
		if err = os.Remove(path); err != nil {
			return err
		}
	}
	listener, err := net.ListenUnix("unixpacket", &net.UnixAddr{Name: path, Net: "unixpacket"})
	if err != nil {
		return err
	}
	defer listener.Close()
	go func() {
		<-ctx.Done()
		listener.Close()
	}()
	for {
		c, err := listener.AcceptUnix()
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer c.Close()
			result := "ok"
			if err := h.handle(ctx, c, cancel); err != nil {
				result = err.Error()
			}
			c.Write([]byte(result))
		}()
	}
}
