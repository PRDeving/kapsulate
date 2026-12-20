package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"sync"
	"text/tabwriter"
	"time"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	channel "github.com/PRDeving/kapsulate/pkg/nodegateway"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

// A binding belongs to one runtime session. The host keeps the listener
// separately, so a resumed guest always gets a fresh signed grant and dial IDs.
type tunnelSet struct {
	mu     sync.Mutex
	closed bool
	ports  map[int]*binding
}

type binding struct {
	*tunnel
	id      string
	bound   bool
	done    chan struct{}
	dials   chan string
	clients map[string]*tunnelClient
	touch   func()
}

type tunnelClient struct {
	conn  *net.TCPConn
	timer *time.Timer // non-nil until the node consumes the dial ID
}

type portInfo struct {
	local.PortMapping
	Status      string `json:"status"`
	Connections int    `json:"connections"`
}

func (set *tunnelSet) reserve(t *tunnel, touch func()) (*binding, error) {
	set.mu.Lock()
	defer set.mu.Unlock()
	if set.closed || set.ports[t.Local] != nil {
		return nil, errors.New("channel closed or port already assigned")
	}
	if set.ports == nil {
		set.ports = make(map[int]*binding)
	}
	b := &binding{tunnel: t, id: hostspec.NewUUID(), done: make(chan struct{}), dials: make(chan string, 32), clients: make(map[string]*tunnelClient), touch: touch}
	set.ports[t.Local] = b
	return b, nil
}

func (set *tunnelSet) lookup(t *tunnel) *binding {
	set.mu.Lock()
	defer set.mu.Unlock()
	b := set.ports[t.Local]
	if b != nil && b.tunnel == t && b.bound {
		return b
	}
	return nil
}

func (set *tunnelSet) remove(t *binding) {
	set.mu.Lock()
	defer set.mu.Unlock()
	if set.ports[t.Local] == t {
		set.closeLocked(t)
	}
}

func (set *tunnelSet) closeLocked(t *binding) {
	delete(set.ports, t.Local)
	close(t.done)
	for _, c := range t.clients {
		if c.timer != nil {
			c.timer.Stop()
		}
		c.conn.Close()
	}
}

func (set *tunnelSet) shutdown() {
	set.mu.Lock()
	defer set.mu.Unlock()
	set.closed = true
	for _, t := range set.ports {
		set.closeLocked(t)
	}
}

func (set *tunnelSet) connect(first *rpc.Frame, stream channel.TunnelStream, send func(*rpc.Frame) error) error {
	set.mu.Lock()
	var t *binding
	for _, p := range set.ports {
		if p.id == first.Ref {
			t = p
			break
		}
	}
	denied := status.Error(codes.PermissionDenied, "tunnel not authorized")
	if t == nil {
		set.mu.Unlock()
		return denied
	}
	if first.GetBind() {
		if t.bound {
			set.mu.Unlock()
			return denied
		}
		t.bound = true
		set.mu.Unlock()
		defer set.remove(t)
		stop := context.AfterFunc(stream.Context(), func() { set.remove(t) })
		defer stop()
		if err := send(&rpc.Frame{Id: hostspec.NewUUID(), Payload: &rpc.Frame_Ready{Ready: true}}); err != nil {
			return err
		}
		for {
			select {
			case <-t.done:
				return nil
			case <-t.tunnel.done:
				return nil
			case <-stream.Context().Done():
				return stream.Context().Err()
			case id := <-t.dials:
				if err := send(&rpc.Frame{Id: id, Payload: &rpc.Frame_Dial{Dial: true}}); err != nil {
					return err
				}
			}
		}
	}
	id := first.GetAttach()
	c := t.clients[id]
	if c == nil || c.timer == nil || !c.timer.Stop() {
		set.mu.Unlock()
		return denied
	}
	c.timer = nil
	set.mu.Unlock()
	defer func() {
		c.conn.Close()
		set.mu.Lock()
		delete(t.clients, id)
		set.mu.Unlock()
	}()
	return bridge(stream, c.conn, t)
}

func (set *tunnelSet) dispatch(t *binding, conn *net.TCPConn) bool {
	id := hostspec.NewUUID()
	set.mu.Lock()
	defer set.mu.Unlock()
	if set.ports[t.Local] != t || len(t.clients) >= 32 {
		return false
	}
	select {
	case t.dials <- id:
		c := &tunnelClient{conn: conn}
		t.clients[id] = c
		c.timer = time.AfterFunc(10*time.Second, func() {
			set.mu.Lock()
			defer set.mu.Unlock()
			delete(t.clients, id)
			conn.Close()
		})
		return true
	default:
		return false
	}
}

// One gRPC stream per TCP connection. Preserve TCP half-closes, so services
// can reply after the caller has finished writing. Never spool stream data.
func bridge(stream channel.TunnelStream, conn *net.TCPConn, t *binding) error {
	results := make(chan error, 2)
	go func() { results <- toNode(stream, conn, t.touch) }()
	go func() { results <- fromNode(stream, conn, t.touch) }()
	for range 2 {
		select {
		case <-t.done:
			return nil
		case <-stream.Context().Done():
			return stream.Context().Err()
		case err := <-results:
			if err != nil {
				return status.Error(codes.Unavailable, "TCP stream interrupted")
			}
		}
	}
	return nil
}

const chunkSize = 32 << 10

func toNode(stream channel.TunnelStream, conn *net.TCPConn, touch func()) error {
	for {
		buf := make([]byte, chunkSize)
		n, err := conn.Read(buf)
		if n > 0 {
			touch()
			if e := stream.Send(&rpc.Frame{Payload: &rpc.Frame_Data{Data: buf[:n]}}); e != nil {
				return e
			}
		}
		if err == io.EOF {
			return stream.Send(&rpc.Frame{Payload: &rpc.Frame_Eof{Eof: true}})
		}
		if err != nil {
			return err
		}
	}
}

func fromNode(stream channel.TunnelStream, conn *net.TCPConn, touch func()) error {
	for {
		frame, err := stream.Recv()
		if err != nil {
			return err
		}
		if frame.GetEof() {
			return conn.CloseWrite()
		}
		data := frame.GetData()
		if len(data) == 0 || len(data) > chunkSize {
			return errors.New("invalid data frame")
		}
		touch()
		if _, err := conn.Write(data); err != nil {
			return err
		}
	}
}

func (s *nodeStream) tunnelCommand(ctx context.Context, cmd *rpc.Command, stderr io.Writer) error {
	id, result, err := s.commands.submit(cmd)
	if err != nil {
		return err
	}
	defer s.commands.forget(id)
	_, err = waitCommand(ctx, id, result, s.done, stderr)
	return err
}

func (s *nodeStream) touch() { s.lastUse.Store(time.Now().UnixMilli()) }

func (s *nodeStream) bind(ctx context.Context, t *tunnel, stderr io.Writer) (*binding, error) {
	if b := s.tunnels.lookup(t); b != nil {
		return b, nil
	}
	b, err := s.tunnels.reserve(t, s.touch)
	if err != nil {
		return nil, err
	}
	grant := &rpc.OpenTunnel{Port: uint32(t.Remote), ExpiresAt: time.Now().Unix() + 30}
	cmd := &rpc.Command{Id: b.id, Action: &rpc.Command_OpenTunnel{OpenTunnel: grant}}
	if err = s.tunnelCommand(ctx, cmd, stderr); err != nil || s.tunnels.lookup(t) != b {
		s.tunnels.remove(b)
		if err == nil {
			err = errors.New("the node is not maintaining the requested tunnel")
		}
		return nil, fmt.Errorf("could not open %d: %w", t.Local, err)
	}
	return b, nil
}

func (s *nodeStream) unbind(ctx context.Context, t *tunnel, stderr io.Writer) error {
	b := s.tunnels.lookup(t)
	if b == nil {
		return nil
	}
	s.tunnels.remove(b)
	cmd := &rpc.Command{Action: &rpc.Command_CloseTunnel{CloseTunnel: &rpc.CloseTunnel{Tunnel: b.id}}}
	return s.tunnelCommand(ctx, cmd, stderr)
}

func (h *host) portOperation(ctx context.Context, m machine, op local.Operation, stdio streams, owner string) error {
	s := h.channels.lookup(m.UUID)
	if op.Action == "ports" {
		rows := h.portList(m.UUID)
		if p, err := m.powerState(); err == nil && p.Sleeping {
			for i := range rows {
				rows[i].Status = "sleeping"
			}
		}
		if op.JSON {
			return json.NewEncoder(stdio.out).Encode(rows)
		}
		if len(rows) == 0 {
			_, err := fmt.Fprintln(stdio.out, "No active tunnels.")
			return err
		}
		w := tabwriter.NewWriter(stdio.out, 0, 4, 2, ' ', 0)
		fmt.Fprintln(w, "LOCAL\tNODE\tSTATE\tCONNECTIONS")
		for _, p := range rows {
			fmt.Fprintf(w, "127.0.0.1:%d\t%d\t%s\t%d\n", p.Local, p.Remote, p.Status, p.Connections)
		}
		return w.Flush()
	}
	ports, err := op.PortMappings()
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	if op.Action == "unforward" {
		t := h.forwards.find(m.UUID, ports[0].Local)
		if t == nil {
			return fmt.Errorf("no local tunnel on port %d for this node", ports[0].Local)
		}
		if err := h.removeForward(m, t); err != nil {
			return err
		}
		if s != nil {
			if err := s.unbind(ctx, t, stdio.err); err != nil {
				return fmt.Errorf("local port closed without node acknowledgment: %w", err)
			}
		}
		fmt.Fprintln(stdio.out, "Tunnel closed:", t.Local)
		return nil
	}
	if s == nil || !h.channels.healthy(m.UUID) {
		return errors.New("a connected node with recent telemetry is required")
	}
	return h.forward(ctx, m, s, ports, stdio, owner)
}
