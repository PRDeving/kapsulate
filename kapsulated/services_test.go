package main

import (
	"bytes"
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func TestServiceSnapshots(t *testing.T) {
	id := hostspec.NewUUID()
	s := &nodeStream{}
	cache := nodeChannels{streams: map[string]*nodeStream{id: s}}
	publish := cache.backend(s, hostspec.DefaultResources()).Metrics
	entry := &rpc.TCPService{Name: "api", Source: "docker", Port: 8080, ContainerPort: 8000, Project: "dev", Loopback: true, Health: "healthy"}
	sample := &rpc.Sample{Metrics: snapshotRequest(), Services: &rpc.ServiceInventory{Entries: []*rpc.TCPService{entry}}}
	must(t, publish(sample))
	inv := cache.read(id, "running", time.Now()).Services
	if inv == nil || len(inv.Entries) != 1 {
		t.Fatal(inv)
	}
	if cache.read(id, "running", time.Now().Add(sampleTTL)).Services != nil {
		t.Fatal("stale inventory")
	}
	rows := inv.withTunnels([]portInfo{
		{PortMapping: local.PortMapping{Local: 9010, Remote: 8080}, Status: "active"},
		{PortMapping: local.PortMapping{Local: 9011, Remote: 8080}, Status: "active"},
		{PortMapping: local.PortMapping{Local: 9012, Remote: 8080}, Status: "opening"},
		{PortMapping: local.PortMapping{Local: 9013, Remote: 80}, Status: "active"},
	})
	if len(inv.Entries[0].Forwarded) != 0 || len(rows.Entries[0].Forwarded) != 2 {
		t.Fatal(rows)
	}
	var out bytes.Buffer
	must(t, rows.print(&out, false))
	for _, want := range []string{"dev/api", "8000", "8080", "healthy", "127.0.0.1:9010, 127.0.0.1:9011"} {
		if !strings.Contains(out.String(), want) {
			t.Fatalf("missing %q in %s", want, out.String())
		}
	}
	sample.Services = &rpc.ServiceInventory{}
	must(t, publish(sample))
	out.Reset()
	must(t, s.last.Services.print(&out, true))
	if out.String() != "{\"entries\":[]}\n" {
		t.Fatal(out.String())
	}
	for _, bad := range []*rpc.ServiceInventory{nil, {Entries: []*rpc.TCPService{entry, entry}},
		{Entries: []*rpc.TCPService{{Name: "ssh", Port: 22, Source: "native"}}},
		{Entries: []*rpc.TCPService{{Name: "bad\nname", Port: 80, Source: "native"}}},
		{Entries: []*rpc.TCPService{{Name: "bad", Port: 65536, Source: "native"}}},
		{Entries: []*rpc.TCPService{{Name: "bad", Port: 80, Source: "docker", ContainerPort: 80, Health: "unknown"}}}} {
		sample.Services = bad
		must(t, publish(sample))
		if s.last.Services != nil || s.last.CPUPercent == nil {
			t.Fatal(s.last)
		}
	}
}

func TestServiceReportAndRemoteRestrictions(t *testing.T) {
	base := t.TempDir()
	h := newHost(filepath.Join(base, "state"), &testDriver{name: "test"})
	m := fixtureMachine(t, h, filepath.Join(base, "source"), hostspec.NewUUID())
	must(t, files.PrivateDir(h.grantPath("")))
	cfg := registration{ID: hostspec.NewUUID()}
	must(t, files.WriteJSON(h.grantPath("host.json"), cfg))
	s := &nodeStream{received: time.Now(), last: usage{Services: &serviceInventory{Entries: []tcpService{{Port: 8080, Name: "api", Project: "private"}}}}}
	h.channels.streams = map[string]*nodeStream{m.UUID: s}
	report, err := h.snapshot()
	must(t, err)
	raw, err := json.Marshal(report)
	must(t, err)
	if bytes.Contains(raw, []byte("private")) || !bytes.Contains(raw, []byte("api")) || s.last.Services.Entries[0].Project != "private" {
		t.Fatal(string(raw))
	}
	for _, port := range []int{0, 22, 65000, 65536, 8080} {
		if h.perform(context.Background(), cfg.ID, job{ID: m.UUID, Action: "forward", Port: port}) == nil {
			t.Fatal("unexpected forward", port)
		}
	}
}
