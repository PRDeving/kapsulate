package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"sync"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/pkg/delegation"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

type agentListener struct {
	net.Listener
	cancel context.CancelFunc
	wg     sync.WaitGroup
}

func (l *agentListener) Close() error {
	l.cancel()
	err := l.Listener.Close()
	l.wg.Wait()
	return err
}
func (h *host) listenAgent(ctx context.Context, path, id string) (net.Listener, error) {
	l, err := net.Listen("unix", path)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(ctx)
	server := &agentListener{Listener: l, cancel: cancel}
	server.wg.Add(1)
	go func() {
		defer server.wg.Done()
		for {
			conn, err := l.Accept()
			if err != nil {
				return
			}
			server.wg.Add(1)
			go func() { defer server.wg.Done(); h.localRequest(ctx, id, conn) }()
		}
	}()
	return server, nil
}

func (h *host) localRequest(ctx context.Context, id string, conn net.Conn) {
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	var q delegation.Request
	dec := json.NewDecoder(io.LimitReader(conn, 20<<20))
	dec.DisallowUnknownFields()
	if dec.Decode(&q) != nil || h.authorize(id, "") != nil {
		return
	}
	conn.SetReadDeadline(time.Time{})
	var reply struct {
		Error, NodeID string
		Nodes         []nodeStatus
		Entries       []delegation.Entry
	}
	var err error
	switch q.Method {
	case "execute":
		if !hostspec.IsUUID(q.Command.Request) {
			return
		}
		// A dropped agent connection must not interrupt an accepted creation.
		if q.Command.Action == "create" {
			reply.NodeID, err = h.acceptCreation(h.power.ctx, id, &q.Command)
		} else {
			err = h.perform(h.power.ctx, id, q.Command)
		}
		h.notifyInventory()
	case "watch":
		select {
		case <-ctx.Done():
			return
		case <-h.inventoryChanged:
		case <-h.channels.journalChanged:
		case <-time.After(30 * time.Second):
			reply.Error = "timeout"
		}
	case "revoke":
		err = h.unlinkRevoked(id)
	case "inventory", "events", "open", "wake":
		report, e := h.snapshot()
		if e != nil {
			return
		}
		nodes := report["nodes"].([]nodeStatus)
		switch q.Method {
		case "inventory":
			h.offers(id, nodes)
			reply.Nodes = nodes
		case "events":
			err = errors.New("unknown node")
			for _, n := range nodes {
				if n.ID == q.Node && n.journal != "" {
					reply.Entries, err = journalBatch(n, q.After)
					break
				}
			}
		default:
			t := h.offers(id, nodes)[q.Stream]
			if t == nil || h.authorize(id, "") != nil {
				return
			}
			if q.Method == "wake" {
				t.wake()
			} else {
				serveLocalStream(ctx, conn, t)
				return
			}
		}
	default:
		return
	}
	if err != nil {
		reply.Error = "operation failed"
		if errors.Is(err, syscall.EADDRINUSE) {
			reply.Error = "port_in_use"
		}
	}
	if q.Method == "revoke" || h.authorize(id, "") == nil {
		json.NewEncoder(conn).Encode(reply)
	}
}

// Only an existing delegated listener can be opened. Check again after
// dialing to prevent a different process from taking over the same port.
func serveLocalStream(ctx context.Context, conn net.Conn, t *tunnel) {
	d := net.Dialer{Timeout: 3 * time.Second}
	target, err := d.DialContext(ctx, "tcp4", t.listener.Addr().String())
	if err != nil {
		return
	}
	defer target.Close()
	stop := context.AfterFunc(ctx, func() { target.Close() })
	defer stop()
	select {
	case <-t.done:
		return
	default:
	}
	if _, err = conn.Write([]byte{1}); err != nil {
		return
	}
	done := make(chan struct{})
	go func() { io.Copy(target, conn); target.(*net.TCPConn).CloseWrite(); close(done) }()
	io.Copy(conn, target)
	conn.(*net.UnixConn).CloseWrite()
	select {
	case <-done:
	case <-ctx.Done():
	case <-t.done:
	}
}
