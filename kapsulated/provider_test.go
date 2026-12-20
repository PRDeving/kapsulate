package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

type testDriver struct {
	name        string
	calls       []string
	node        provider.Node
	status      string
	resizeErr   error
	internetErr error
}

func (d *testDriver) Name() string                           { return d.name }
func (d *testDriver) Open(n provider.Node) provider.Instance { d.node = n; return d }
func (d *testDriver) call(action string) error               { d.calls = append(d.calls, action); return nil }
func (d *testDriver) Prepare(context.Context, provider.Options, io.Writer) error {
	return d.call("prepare")
}
func (d *testDriver) Start(context.Context, io.Writer) error { return d.call("start") }
func (d *testDriver) Status() (string, error) {
	if d.status != "" {
		return d.status, d.call("status")
	}
	return "running", d.call("status")
}
func (d *testDriver) Stop(context.Context) error { return d.call("stop") }
func (d *testDriver) SetInternet(enabled bool) error {
	d.call("internet " + internetMode(enabled))
	return d.internetErr
}
func (d *testDriver) Resize(_ context.Context, next hostspec.Resources, _ io.Writer) error {
	d.call("resize")
	return d.resizeErr
}
func (d *testDriver) Logs(context.Context, int, bool, io.Writer) error { return d.call("logs") }
func (d *testDriver) Destroy(context.Context, io.Writer) error         { return d.call("destroy") }
func (d *testDriver) SSH(context.Context, provider.AuthorizeSSH, io.Reader, io.Writer, io.Writer) error {
	return d.call("ssh")
}
func TestStoredProviderOwnsLifecycleAfterChangingDefault(t *testing.T) {
	ctx := context.Background()
	devnull, err := os.OpenFile(os.DevNull, os.O_RDWR, 0)
	must(t, err)
	defer devnull.Close()
	stdio := streams{devnull, devnull, devnull}
	first, second := &testDriver{name: "first"}, &testDriver{name: "second"}
	h := newHost(t.TempDir(), first)
	must(t, h.node(ctx, local.Operation{Action: "create"}, stdio, ""))
	id := first.node.UUID
	if !first.node.Internet || !hostspec.IsUUID(id) || first.node.Resources != hostspec.DefaultResources() {
		t.Fatal(first.node)
	}
	h = newHost(h.root, second)
	if err := h.node(ctx, local.Operation{Action: "destroy", Target: id}, stdio, ""); err == nil || !strings.Contains(err.Error(), "unknown") {
		t.Fatal("missing provider accepted", err)
	}
	h = newHost(h.root, second, first)
	_, err = h.snapshot()
	must(t, err)
	const message = "  arbitrary @input\n$(echo hello)  "
	for _, action := range []string{"stop", "start", "destroy"} {
		op := local.Operation{Action: action, Target: id}
		if action == "destroy" {
			if err := h.node(ctx, local.Operation{Action: "ssh", Target: id}, stdio, ""); err == nil || !strings.Contains(err.Error(), "telemetry") {
				t.Fatal("SSH bypassed telemetry", err)
			}
			err := h.node(ctx, local.Operation{Action: "send", Target: id, Message: message}, stdio, "")
			if err == nil || !strings.Contains(err.Error(), "gRPC") {
				t.Fatal("command bypassed authenticated channel", err)
			}
		}
		must(t, h.node(ctx, op, stdio, ""))
	}
	if strings.Join(first.calls, ",") != "prepare,start,status,stop,start,status,status,destroy" || len(second.calls) > 0 {
		t.Fatal(first.calls, second.calls)
	}
	if _, err = h.resolve(id); err == nil {
		t.Fatal("still registered")
	}
}

func TestNodeNamePersistsInLocalAndRemoteInventory(t *testing.T) {
	for _, mode := range []string{"empty", "fs"} {
		t.Run(mode, func(t *testing.T) {
			driver := &testDriver{name: "test"}
			h := newHost(t.TempDir(), driver)
			out, err := os.CreateTemp(t.TempDir(), "output")
			must(t, err)
			defer out.Close()
			stdio := streams{out: out, err: os.Stderr}
			create := local.Operation{Action: "create", Name: "Design 1"}
			if mode == "fs" {
				create.FS = t.TempDir()
			}
			must(t, h.node(context.Background(), create, stdio, ""))
			id := driver.node.UUID
			h = newHost(h.root, driver)
			if mode == "fs" {
				must(t, h.node(context.Background(), create, stdio, ""))
				conflict := create
				conflict.Name = "other"
				if err := h.node(context.Background(), conflict, stdio, ""); err == nil {
					t.Fatal("create accepted a different name for the same folder")
				}
			}
			nodes, err := h.inventory(os.Stderr)
			must(t, err)
			if len(nodes) != 1 || nodes[0].UUID != id || nodes[0].Name != create.Name {
				t.Fatal(nodes)
			}
			report, err := h.snapshot()
			must(t, err)
			remote := report["nodes"].([]nodeStatus)
			if len(remote) != 1 || remote[0].ID != id || remote[0].Name != create.Name {
				t.Fatal(remote)
			}
		})
	}
}

func TestResizeAndRestartLifecycle(t *testing.T) {
	ctx := context.Background()
	base := t.TempDir()
	driver := &testDriver{name: "fake"}
	h := newHost(filepath.Join(base, "state"), driver)
	m := fixtureMachine(t, h, filepath.Join(base, "project"), hostspec.NewUUID())
	devnull, err := os.OpenFile(os.DevNull, os.O_WRONLY, 0)
	must(t, err)
	defer devnull.Close()
	run := func(op local.Operation, calls string, succeeds bool) {
		t.Helper()
		op.Target = m.UUID
		driver.calls = nil
		err := h.node(ctx, op, streams{out: devnull, err: devnull}, "")
		if (err == nil) != succeeds || strings.Join(driver.calls, ",") != calls {
			t.Fatalf("got %v, %v", driver.calls, err)
		}
		must(t, m.load(m.UUID))
	}
	run(local.Operation{Action: "restart"}, "stop,start", true)
	op := local.Operation{Action: "resize", Resources: hostspec.Resources{CPU: 5}}
	run(op, "status", false)
	op.Restart = true
	op.Resources.StorageMiB = 2048
	run(op, "", false)
	op.Resources.StorageMiB = 65536
	driver.resizeErr = errors.New("failed")
	run(op, "status,stop,resize", false)
	if m.Resources != hostspec.DefaultResources() {
		t.Fatal(m.Resources)
	}
	driver.resizeErr = nil
	run(op, "status,stop,resize,start", true)
	if m.Resources != (hostspec.Resources{CPU: 5, RAMMiB: 4096, StorageMiB: 65536}) || driver.node.Resources != m.Resources {
		t.Fatal(m.Resources, driver.node.Resources)
	}
	driver.status = "stopped"
	op.Resources = hostspec.Resources{RAMMiB: 8192}
	run(op, "status,resize", true)
	if m.Resources != (hostspec.Resources{CPU: 5, RAMMiB: 8192, StorageMiB: 65536}) {
		t.Fatal(m.Resources)
	}
	run(op, "", true)
}

func TestInspectionUsesStoredProviderAndReportsUnavailable(t *testing.T) {
	base := t.TempDir()
	d := &testDriver{name: "one"}
	h := newHost(filepath.Join(base, "state"), d)
	m := fixtureMachine(t, h, filepath.Join(base, "project"), hostspec.NewUUID())
	query := func(op local.Operation, result any) {
		t.Helper()
		f, err := os.CreateTemp(base, "result")
		must(t, err)
		defer f.Close()
		op.JSON = true
		must(t, h.node(context.Background(), op, streams{out: f, err: os.Stderr}, ""))
		_, err = f.Seek(0, 0)
		must(t, err)
		must(t, json.NewDecoder(f).Decode(result))
	}
	var n nodeInfo
	query(local.Operation{Action: "status", Target: m.Source}, &n)
	if n.UUID != m.UUID || n.Name != "node-"+m.UUID[:8] || n.Source != m.Source || n.State != "running" || n.Resources != m.Resources || !n.Provisioned {
		t.Fatal(n)
	}
	must(t, h.node(context.Background(), local.Operation{Action: "logs", Target: m.UUID}, streams{out: os.Stdout}, ""))
	if strings.Join(d.calls, ",") != "status,logs" {
		t.Fatal(d.calls)
	}
	ram, disk := 372, 4102
	h.channels.streams = map[string]*nodeStream{m.UUID: {received: time.Now(), last: usage{RAMMiB: &ram, StorageMiB: &disk}}}
	var nodes []nodeInfo
	query(local.Operation{Action: "list"}, &nodes)
	if len(nodes) != 1 || usageCell(nodes[0].Usage.RAMMiB, nodes[0].Resources.RAMMiB) != "372/4096" ||
		usageCell(nodes[0].Usage.StorageMiB, nodes[0].Resources.StorageMiB) != "4102/32768" {
		t.Fatal(nodes)
	}
	h = newHost(h.root, &testDriver{name: "other"})
	nodes = nil
	query(local.Operation{Action: "list"}, &nodes)
	if len(nodes) != 1 || nodes[0].State != "unavailable" || nodes[0].Error == "" || nodes[0].Provider != "one" ||
		nodes[0].Usage != (usage{}) {
		t.Fatal(nodes)
	}
}

func TestInternetChangesPersistOnlyAfterProviderConfirmation(t *testing.T) {
	ctx := context.Background()
	base := t.TempDir()
	driver := &testDriver{name: "test"}
	h := newHost(filepath.Join(base, "registry"), driver)
	must(t, os.Mkdir(h.root, 0700))
	project := filepath.Join(base, "project")
	must(t, os.Mkdir(project, 0700))
	out, err := os.Create(filepath.Join(base, "output"))
	must(t, err)
	defer out.Close()
	stdio := streams{in: out, out: out, err: out}
	create := local.Operation{Action: "create", FS: project, Internet: "off"}
	must(t, h.node(ctx, create, stdio, ""))
	node := driver.node
	if node.Internet {
		t.Fatal("offline setting not supplied before preparation and start")
	}
	create.Internet = "on"
	if err := h.node(ctx, create, stdio, ""); err == nil {
		t.Fatal("create changed an existing node")
	}
	create.Internet = ""
	must(t, h.node(ctx, create, stdio, ""))
	if driver.node.Internet {
		t.Fatal("create silently enabled internet")
	}
	change := func(mode, calls string, succeeds, want bool) {
		t.Helper()
		driver.calls = nil
		op := local.Operation{Action: "internet", Target: node.UUID, Internet: mode}
		err := h.node(ctx, op, stdio, "")
		if (err == nil) != succeeds || strings.Join(driver.calls, ",") != calls {
			t.Fatalf("mode %q calls %v err %v", mode, driver.calls, err)
		}
		m, err := h.resolve(project)
		must(t, err)
		must(t, m.load(node.UUID))
		if m.Internet != want || m.Resources != node.Resources {
			t.Fatal(m.record)
		}
	}
	change("", "", true, false)
	driver.internetErr = errors.New("provider unavailable")
	change("on", "status,internet on", false, false)
	driver.internetErr = nil
	change("on", "status,internet on", true, true)
	change("off", "status,internet off", true, false)
	driver.status = "stopped"
	change("on", "status", true, true)
	if err := h.node(ctx, local.Operation{Action: "internet", Target: node.UUID, Internet: "off"}, stdio, "saas"); err == nil {
		t.Fatal("accepted remote network change")
	}
}
