package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"time"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	channel "github.com/PRDeving/kapsulate/pkg/nodegateway"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

type nodeStream struct {
	sessions atomic.Int32
	lastUse  atomic.Int64
	auth     *channel.Channel
	commands *mailbox
	tunnels  tunnelSet
	cancel   context.CancelFunc
	done     chan struct{}
	received time.Time
	last     usage
}

type nodeChannels struct {
	journalChanged chan struct{}
	powerChanged   func(string)
	mu             sync.Mutex
	streams        map[string]*nodeStream
	wg             sync.WaitGroup
}

func (t *nodeChannels) watch(ctx context.Context, id string, limits hostspec.Resources, source provider.ChannelSource, dir string) error {
	if source == nil {
		return nil
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.streams[id] != nil {
		return nil
	}
	if t.streams == nil {
		t.streams = make(map[string]*nodeStream)
	}
	auth, err := channel.Open(filepath.Join(dir, "connection"), id)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(ctx)
	s := &nodeStream{auth: auth, commands: newMailbox(filepath.Join(dir, "events.db"), id), cancel: cancel, done: make(chan struct{})}
	t.streams[id] = s
	t.wg.Add(1)
	go func() {
		defer t.wg.Done()
		defer close(s.done)
		defer cancel()
		server := auth.Server(t.backend(s, limits))
		err := source.ServeChannel(ctx, server)
		s.tunnels.shutdown()
		server.Stop()
		t.mu.Lock()
		if t.streams[id] == s {
			delete(t.streams, id)
		}
		t.mu.Unlock()
		if err != nil && ctx.Err() == nil {
			fmt.Fprintln(os.Stderr, "gRPC channel", id, err)
		}
	}()
	return nil
}

func (t *nodeChannels) forget(id string) {
	t.mu.Lock()
	s := t.streams[id]
	delete(t.streams, id)
	t.mu.Unlock()
	if s != nil {
		s.cancel()
		<-s.done
	}
}

func (h *host) restoreChannels(ctx context.Context) {
	nodes, err := h.inventory(os.Stderr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "gRPC channels:", err)
		return
	}
	for _, n := range nodes {
		if m, err := h.registered(n.Source, n.UUID); err == nil {
			m.UUID = n.UUID
			if n.State == "running" || n.State == "sleeping" || n.State == "paused" {
				if err := h.restoreForwards(m); err != nil {
					fmt.Fprintln(os.Stderr, "Port forwards", m.UUID, err)
				}
			}
			h.trackPower(m)
		}
		if n.State == "running" || n.State == "paused" {
			if err := h.channels.watch(ctx, n.UUID, n.Resources, n.source, filepath.Join(h.root, n.Project, "host")); err != nil {
				fmt.Fprintln(os.Stderr, "gRPC channel", n.UUID, err)
			}
		}
		h.power.notify(n.UUID)
	}
}

func (t *nodeChannels) lookup(id string) *nodeStream {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.streams[id]
}

func (t *nodeChannels) connected(id string) bool {
	s := t.lookup(id)
	return s != nil && s.auth != nil && s.auth.Connected()
}

func (t *nodeChannels) backend(s *nodeStream, limits hostspec.Resources) channel.Backend {
	return channel.Backend{
		Events: func(batch *rpc.Batch) (int64, error) {
			ack, err := s.commands.publish(batch)
			if err == nil {
				select {
				case t.journalChanged <- struct{}{}:
				default:
				}
			}
			if err == nil && t.powerChanged != nil {
				for _, e := range batch.Events {
					if activityEvent(e.Source, e.Kind) {
						t.powerChanged(s.commands.id)
						break
					}
				}
			}
			return ack, err
		},
		Tunnel:   s.tunnels.connect,
		Commands: s.commands.subscribe,
		Metrics: func(req *rpc.Sample) error {
			sample, ok := decodeMetrics(req.Metrics, limits)
			if !ok {
				return status.Error(codes.InvalidArgument, "invalid Kapsulate gauges")
			}
			sample.Services = decodeServices(req.Services)
			t.mu.Lock()
			s.last, s.received = sample, time.Now()
			t.mu.Unlock()
			return nil
		},
	}
}
