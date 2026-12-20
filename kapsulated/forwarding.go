package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"sort"
	"sync"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

// A listener belongs to the host, not to the guest's current gRPC session.
// Only the mapping and service identity survive a daemon restart. All grants
// and connection IDs are regenerated.
type forwardSpec struct {
	local.PortMapping
	Owner         string `json:"owner,omitempty"`
	Service       string `json:"service,omitempty"`
	Source        string `json:"source,omitempty"`
	ContainerPort int    `json:"container_port,omitempty"`
}

type tunnel struct {
	forwardSpec
	proxy    *publication
	listener *net.TCPListener
	done     chan struct{}
	wake     func()
}

type forwardRegistry struct {
	mu    sync.Mutex
	nodes map[string][]*tunnel
	wg    sync.WaitGroup
}

func (r *forwardRegistry) list(id string) []*tunnel {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]*tunnel(nil), r.nodes[id]...)
}

func (r *forwardRegistry) find(id string, port int) *tunnel {
	for _, t := range r.list(id) {
		if t.Local == port {
			return t
		}
	}
	return nil
}

func (r *forwardRegistry) close(id string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, t := range r.nodes[id] {
		t.close()
	}
	delete(r.nodes, id)
}

func (r *forwardRegistry) shutdown() {
	r.mu.Lock()
	for id, ports := range r.nodes {
		for _, t := range ports {
			t.close()
		}
		delete(r.nodes, id)
	}
	r.mu.Unlock()
	r.wg.Wait()
}

func (t *tunnel) close() {
	close(t.done)
	t.listener.Close()
}

func (h *host) portList(id string) []portInfo {
	rows := []portInfo{}
	s := h.channels.lookup(id)
	for _, t := range h.forwards.list(id) {
		row := portInfo{PortMapping: t.PortMapping, Status: "active"}
		if s != nil {
			s.tunnels.mu.Lock()
			if b := s.tunnels.ports[t.Local]; b != nil && b.tunnel == t {
				row.Connections = len(b.clients)
			}
			s.tunnels.mu.Unlock()
		}
		rows = append(rows, row)
	}
	sort.Slice(rows, func(i, j int) bool { return rows[i].Local < rows[j].Local })
	return rows
}

func listenForward(spec forwardSpec) (*tunnel, error) {
	if spec.Local < 1 || spec.Local > 65535 || spec.Remote < 1 || spec.Remote > 65535 || spec.Remote == 22 ||
		(spec.Owner != "" && (!hostspec.IsUUID(spec.Owner) || !serviceName.MatchString(spec.Service))) {
		return nil, errors.New("invalid saved port forward")
	}
	l, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: spec.Local})
	if err != nil {
		return nil, fmt.Errorf("could not reserve local port %d: %w", spec.Local, err)
	}
	t := &tunnel{forwardSpec: spec, listener: l, done: make(chan struct{})}
	if spec.Owner != "" {
		t.proxy = &publication{owner: spec.Owner, key: hostspec.NewUUID()}
	}
	return t, nil
}

func saveForwards(m machine, all []*tunnel) error {
	specs := make([]forwardSpec, 0, len(all))
	for _, t := range all {
		specs = append(specs, t.forwardSpec)
	}
	return files.WriteJSON(m.path("forwards.json"), specs)
}

// All changes to a node's list hold its lifecycle lock. Bind every requested
// port before committing a multi-port operation.
func (h *host) forward(ctx context.Context, m machine, s *nodeStream, ports []local.PortMapping, stdio streams, owner string) error {
	previous := h.forwards.list(m.UUID)
	if len(previous)+len(ports) > local.MaxTunnels {
		return fmt.Errorf("maximum of %d tunnels per node", local.MaxTunnels)
	}
	var opened []*tunnel
	committed := false
	defer func() {
		if !committed {
			for _, t := range opened {
				t.close()
				s.unbind(ctx, t, io.Discard)
			}
		}
	}()
	for _, p := range ports {
		spec := forwardSpec{PortMapping: p, Owner: owner}
		if owner != "" {
			if inv := h.channels.read(m.UUID, "running", time.Now()).Services; inv != nil {
				for _, svc := range inv.Entries {
					if svc.Port == p.Remote && svc.Loopback {
						spec.Service, spec.Source, spec.ContainerPort = svc.Name, svc.Source, svc.ContainerPort
					}
				}
			}
		}
		t, err := listenForward(spec)
		if err != nil {
			return err
		}
		opened = append(opened, t)
	}
	for _, t := range opened {
		if _, err := s.bind(ctx, t, stdio.err); err != nil {
			return err
		}
	}
	if err := saveForwards(m, append(previous, opened...)); err != nil {
		return err
	}
	committed = true
	for _, t := range opened {
		h.listen(m, t)
		fmt.Fprintf(stdio.out, "127.0.0.1:%d -> node 127.0.0.1:%d\n", t.Local, t.Remote)
	}
	s.touch()
	return nil
}

func (h *host) removeForward(m machine, t *tunnel) error {
	all := h.forwards.list(m.UUID)
	kept := all[:0]
	for _, other := range all {
		if other != t {
			kept = append(kept, other)
		}
	}
	if err := saveForwards(m, kept); err != nil {
		return err
	}
	h.forwards.mu.Lock()
	h.forwards.nodes[m.UUID] = kept
	t.close()
	h.forwards.mu.Unlock()
	return nil
}

func (h *host) restoreForwards(m machine) error {
	lock, err := files.LockDir(m.dir)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err = m.load(m.UUID); err != nil {
		return err
	}
	var specs []forwardSpec
	err = files.ReadJSON(m.path("forwards.json"), &specs)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	if len(specs) > local.MaxTunnels {
		return errors.New("too many saved port forwards")
	}
	for _, spec := range specs {
		if h.forwards.find(m.UUID, spec.Local) != nil {
			continue
		}
		t, err := listenForward(spec)
		if err != nil {
			fmt.Fprintln(os.Stderr, "Port forward", m.UUID, err)
			continue
		}
		h.listen(m, t)
	}
	return nil
}

func (h *host) listen(m machine, t *tunnel) {
	r := &h.forwards
	t.wake = func() {
		r.mu.Lock()
		defer r.mu.Unlock()
		select {
		case <-t.done:
			return
		default:
		}
		if t.proxy.waking.CompareAndSwap(false, true) {
			r.wg.Add(1)
			go func() {
				defer r.wg.Done()
				defer t.proxy.waking.Store(false)
				if err := h.serveForward(m, t, nil); err != nil && !errors.Is(err, net.ErrClosed) {
					fmt.Fprintln(os.Stderr, "Resume", m.UUID, err)
				}
			}()
		}
	}
	r.mu.Lock()
	if r.nodes == nil {
		r.nodes = make(map[string][]*tunnel)
	}
	r.nodes[m.UUID] = append(r.nodes[m.UUID], t)
	r.mu.Unlock()
	r.wg.Add(1)
	go func() {
		defer r.wg.Done()
		pending := make(chan struct{}, 32)
		for {
			conn, err := t.listener.AcceptTCP()
			if err != nil {
				return
			}
			select {
			case pending <- struct{}{}:
				r.wg.Add(1)
				go func() {
					defer r.wg.Done()
					defer func() { <-pending }()
					if err := h.serveForward(m, t, conn); err != nil {
						conn.Close()
					}
				}()
			default:
				conn.Close()
			}
		}
	}()
}

// Serializing on the existing lifecycle lock coalesces concurrent wakeups and
// ensures a close or manual stop cannot be undone by queued connections.
// A nil connection is an authenticated browser wake request, not app traffic.
func (h *host) serveForward(m machine, t *tunnel, conn *net.TCPConn) error {
	lock, err := files.LockDir(m.dir)
	if err != nil {
		return err
	}
	defer lock.Close()
	ctx := h.power.ctx
	if ctx.Err() != nil || h.forwards.find(m.UUID, t.Local) != t {
		return net.ErrClosed
	}
	if err = m.load(m.UUID); err != nil {
		return err
	}
	p, err := m.powerState()
	if err != nil {
		return err
	}
	if p.Sleeping {
		if p.Policy != "auto" || !p.WakeOnDemand {
			return net.ErrClosed
		}
		instance, err := h.instance(m)
		if err != nil {
			return err
		}
		defer h.power.notify(m.UUID)
		if err = h.resume(ctx, m, instance, p, os.Stderr, t); err != nil {
			return err
		}
	}
	s := h.channels.lookup(m.UUID)
	if s == nil || !h.channels.healthy(m.UUID) {
		return net.ErrClosed
	}
	if t.proxy != nil && !t.matches(h.channels.read(m.UUID, "running", time.Now()).Services) {
		return net.ErrClosed
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	b, err := s.bind(ctx, t, io.Discard)
	if err != nil {
		return err
	}
	s.touch()
	if conn != nil && !s.tunnels.dispatch(b, conn) {
		return net.ErrClosed
	}
	return nil
}

func (t *tunnel) matches(inv *serviceInventory) bool {
	if inv != nil {
		for _, svc := range inv.Entries {
			if svc.Port == t.Remote && svc.Loopback && svc.Name == t.Service && svc.Source == t.Source && svc.ContainerPort == t.ContainerPort {
				return true
			}
		}
	}
	return false
}

func (h *host) clearForwards(m machine) error {
	if err := os.Remove(m.path("forwards.json")); err != nil && !os.IsNotExist(err) {
		return err
	}
	h.forwards.close(m.UUID)
	return nil
}
