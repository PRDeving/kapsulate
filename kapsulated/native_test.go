package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func fixtureMachine(t *testing.T, h *host, source, id string) machine {
	t.Helper()
	m, err := h.project(source)
	must(t, err)
	must(t, os.MkdirAll(m.path(), 0700))
	m.UUID = id
	m.Mode = "fs"
	m.Resources = hostspec.DefaultResources()

	must(t, files.WriteJSON(m.path("launcher.json"), m.record))
	must(t, files.WritePrivate(m.path("provisioned"), nil))
	return m
}

func TestRegistryRetainsIdentityWhenSourceMoves(t *testing.T) {
	base := t.TempDir()
	h := newHost(filepath.Join(base, "state"), &testDriver{name: "test"})
	m := fixtureMachine(t, h, filepath.Join(base, "A repository"), hostspec.NewUUID())
	got, err := h.resolve(m.UUID)
	must(t, err)
	must(t, got.load(m.UUID))
	if got.Source != m.Source || !strings.HasPrefix(got.Project, "a-repository-") {
		t.Fatal(got)
	}
	if err := got.load(hostspec.NewUUID()); err == nil {
		t.Fatal("accepted a replacement node")
	}
	fixtureMachine(t, h, filepath.Join(base, "other"), m.UUID)
	if _, err := h.resolve(m.UUID); err == nil {
		t.Fatal("ambiguous UUID")
	}
	for _, target := range []string{base, h.root, filepath.Join(h.root, "data")} {
		if _, err := h.project(target); err == nil {
			t.Errorf("overlap allowed for %s", target)
		}
	}
}

func TestRejectLinkedRegistry(t *testing.T) {
	base := t.TempDir()
	h := newHost(filepath.Join(base, "state"), &testDriver{name: "test"})
	m := fixtureMachine(t, h, filepath.Join(base, "demo"), hostspec.NewUUID())
	must(t, os.Rename(m.path(), filepath.Join(base, "foreign")))
	must(t, os.Symlink(filepath.Join(base, "foreign"), m.path()))
	if err := m.load(m.UUID); err == nil {
		t.Fatal("linked metadata accepted")
	}
	if _, err := h.resolve(m.UUID); err == nil {
		t.Fatal("linked UUID resolved")
	}
}

func TestNodeResourcePersistence(t *testing.T) {
	base := t.TempDir()
	h := newHost(filepath.Join(base, "state"), &testDriver{name: "test"})
	m := fixtureMachine(t, h, filepath.Join(base, "demo"), hostspec.NewUUID())
	must(t, os.Mkdir(m.Source, 0700))
	path := m.path("launcher.json")
	m.Resources = hostspec.Resources{CPU: 3, RAMMiB: 3072, StorageMiB: 24576}
	must(t, files.WriteJSON(path, m.record))
	for _, r := range []hostspec.Resources{{CPU: 2}, {RAMMiB: 1024}, {StorageMiB: 32768}} {
		op := local.Operation{Action: "create", FS: m.Source, Resources: r}
		if err := h.node(context.Background(), op, streams{}, ""); err == nil || !strings.Contains(err.Error(), "different resources") {
			t.Fatalf("conflicting create %+v: %v", r, err)
		}
	}
	got, err := h.resolve(m.UUID)
	must(t, err)
	must(t, got.load(m.UUID))
	if got.Resources != m.Resources {
		t.Fatalf("resources changed: %+v", got.Resources)
	}
}

func TestBYODReportsOnlyCurrentMeasurements(t *testing.T) {
	base := t.TempDir()
	driver := &testDriver{name: "test"}
	h := newHost(filepath.Join(base, "state"), driver)
	m := fixtureMachine(t, h, filepath.Join(base, "private"), hostspec.NewUUID())
	cpu, ram, disk, active, uptime := 24.5, 512, 2048, false, int64(15)
	s := &nodeStream{last: usage{CPUPercent: &cpu, RAMMiB: &ram, StorageMiB: &disk,
		RuntimeActive: &active, UptimeSeconds: &uptime}, received: time.Now()}
	h.channels.streams = map[string]*nodeStream{m.UUID: s}
	node := func() nodeStatus {
		report, err := h.snapshot()
		must(t, err)
		return report["nodes"].([]nodeStatus)[0]
	}
	item := node()
	if item.Resources != m.Resources || item.Usage == nil || item.Usage.CPUPercent != &cpu ||
		item.Usage.RuntimeActive != &active || item.Usage.AgeSeconds == nil {
		t.Fatal(item)
	}
	s.received = time.Now().Add(-sampleTTL)
	if u := node().Usage; u == nil || u.CPUPercent != nil || u.RuntimeActive != nil || *u.AgeSeconds < 15 {
		t.Fatal("stale telemetry leaked")
	}
	driver.status = "stopped"
	if node().Usage != nil {
		t.Fatal("stopped node reported telemetry")
	}
}

func TestDelayedRevocationPreservesNewLink(t *testing.T) {
	h := newHost(t.TempDir(), &testDriver{name: "test"})
	must(t, files.PrivateDir(h.grantPath("")))
	cfg := registration{ID: hostspec.NewUUID()}
	must(t, files.WriteJSON(h.grantPath("host.json"), cfg))
	if err := h.unlinkRevoked(hostspec.NewUUID()); err == nil {
		t.Fatal("accepted revocation for another registration")
	}
	must(t, h.authorize(cfg.ID, ""))

}

func TestRemoteAuthorityAndReport(t *testing.T) {
	base := t.TempDir()
	h := newHost(filepath.Join(base, "state"), &testDriver{name: "test"})
	m := fixtureMachine(t, h, filepath.Join(base, "private"), hostspec.NewUUID())
	must(t, files.PrivateDir(h.grantPath("")))
	cfg := registration{ID: hostspec.NewUUID(), Name: "laptop"}
	must(t, files.WriteJSON(h.grantPath("host.json"), cfg))
	report, err := h.snapshot()
	must(t, err)
	if len(report) != 1 || report["nodes"] == nil {
		t.Fatalf("expected only the node inventory, got %v", report)
	}
	raw, err := json.Marshal(report)
	must(t, err)
	for _, secret := range []string{"private", "secret", base, "panel", "tasks", `"source"`} {
		if bytes.Contains(raw, []byte(secret)) {
			t.Fatalf("disclosed %q", secret)
		}
	}
	if !bytes.Contains(raw, []byte(m.UUID)) || !bytes.Contains(raw, []byte("node-"+m.UUID[:8])) {
		t.Fatal("missing node")
	}
	for _, action := range []string{"destroy", "ssh", "create", "overview", "tasks", "host-register", "list", "status", "logs", "restart", "resize"} {
		if err := h.perform(context.Background(), cfg.ID, job{ID: m.UUID, Action: action}); err == nil {
			t.Errorf("remote %s allowed", action)
		}
	}
	for _, j := range []job{
		{ID: m.UUID, Action: "send", Request: hostspec.NewUUID(), Message: "  "},
		{ID: m.UUID, Action: "send", Request: hostspec.NewUUID(), Message: "hi", Port: 22},
		{ID: m.UUID, Action: "send", Message: "hi"},
		{ID: m.UUID, Action: "start", Message: "hi"},
	} {
		if h.perform(context.Background(), cfg.ID, j) == nil {
			t.Fatal("invalid remote prompt accepted")
		}
	}
	for _, j := range []job{{ID: m.UUID, Action: "stop"}, {ID: hostspec.NewUUID(), Action: "start"}} {
		if err := h.perform(context.Background(), hostspec.NewUUID(), j); err == nil {
			t.Fatal("wrong owner")
		}
	}
	stop := job{ID: m.UUID, Action: "stop"}
	must(t, h.perform(context.Background(), cfg.ID, stop))
	if h.perform(context.Background(), "", stop) == nil || h.perform(context.Background(), cfg.ID, job{ID: hostspec.NewUUID(), Action: "stop"}) == nil {
		t.Fatal("missing host or unknown node accepted")
	}
	added := fixtureMachine(t, h, filepath.Join(base, "new"), hostspec.NewUUID())
	report, err = h.snapshot()
	must(t, err)
	if len(report["nodes"].([]nodeStatus)) != 2 {
		t.Fatal(report)
	}
	must(t, os.Remove(added.path("provisioned")))
	if h.perform(context.Background(), cfg.ID, job{ID: added.UUID, Action: "stop"}) == nil {
		t.Fatal("unprepared node accepted")
	}
	must(t, os.Remove(m.path("launcher.json")))
	report, err = h.snapshot()
	must(t, err)
	if nodes := report["nodes"].([]nodeStatus); len(nodes) != 1 || nodes[0].ID != added.UUID || nodes[0].State != "unavailable" {
		t.Fatal(nodes)
	}
	must(t, files.WritePrivate(added.path("provisioned"), nil))
	must(t, os.Remove(h.grantPath("host.json")))
	if h.perform(context.Background(), cfg.ID, job{ID: added.UUID, Action: "stop"}) == nil {
		t.Fatal("unregistered host accepted")
	}
}

func TestPrivateNodesAreIndependentAndAddressableByUUID(t *testing.T) {
	h := newHost(t.TempDir(), &testDriver{name: "test"})
	ids := map[string]bool{}
	for range 2 {
		m, err := h.newNode(local.Operation{Action: "create"})
		must(t, err)
		if !hostspec.IsUUID(m.UUID) || ids[m.UUID] || m.Source != "" || m.Mode != "empty" {
			t.Fatalf("unexpected private node: %+v", m)
		}
		ids[m.UUID] = true
		m.Resources = hostspec.DefaultResources()
		must(t, os.MkdirAll(m.path(), 0700))
		must(t, files.WriteJSON(m.path("launcher.json"), m.record))
		got, err := h.resolve(m.UUID)
		must(t, err)
		must(t, got.load(m.UUID))
		if got.dir != m.dir || got.Mode != m.Mode {
			t.Fatal(got)
		}
	}
}

func TestShareRequiresExistingDirectoryOutsideRegistry(t *testing.T) {
	base := t.TempDir()
	h := newHost(filepath.Join(base, "state"), &testDriver{name: "test"})
	project := filepath.Join(base, "my project")
	alias := filepath.Join(base, "link")
	must(t, os.Mkdir(project, 0700))
	must(t, os.Symlink(project, alias))
	for _, path := range []string{base, h.root, filepath.Join(base, "missing")} {
		if _, err := h.newNode(local.Operation{Action: "create", FS: path}); err == nil {
			t.Fatalf("accepted %s", path)
		}
	}
	m, err := h.newNode(local.Operation{Action: "create", FS: alias})
	must(t, err)
	if m.Source != project || m.Mode != "fs" {
		t.Fatal(m)
	}
}
