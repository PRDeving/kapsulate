package main

import (
	"context"
	"io"
	"os"
	"testing"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	rpc "github.com/PRDeving/kapsulate/pkg/delegation"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

type preparingDriver struct {
	testDriver
	preparing, resume chan struct{}
	failure           error
}

func (d *preparingDriver) Open(n provider.Node) provider.Instance { d.node = n; return d }
func (d *preparingDriver) Prepare(_ context.Context, opts provider.Options, _ io.Writer) error {
	opts.Progress("downloading")
	close(d.preparing)
	<-d.resume
	return d.failure
}

func TestLocalCreationReportsBeforeLauncherExists(t *testing.T) {
	d := &preparingDriver{testDriver: testDriver{name: "test"}, preparing: make(chan struct{}), resume: make(chan struct{})}
	h := newHost(t.TempDir(), d)
	done := make(chan error, 1)
	go func() {
		done <- h.node(context.Background(), local.Operation{Action: "create", Name: "Project"}, streams{out: os.Stdout, err: os.Stderr}, "")
	}()
	select {
	case err := <-done:
		t.Fatal("creation ended early", err)
	case <-d.preparing:
	}
	snapshot, err := h.snapshot()
	close(d.resume)
	must(t, err)
	must(t, <-done)
	nodes := snapshot["nodes"].([]nodeStatus)
	if len(nodes) != 1 || nodes[0].ID != d.node.UUID || nodes[0].Name != "Project" || nodes[0].Provisioning != "downloading" || nodes[0].State != "unavailable" {
		t.Fatal(nodes)
	}
	snapshot, err = h.snapshot()
	must(t, err)
	nodes = snapshot["nodes"].([]nodeStatus)
	if len(nodes) != 1 || nodes[0].ID != d.node.UUID || nodes[0].Name != "Project" || nodes[0].Provisioning != "" || nodes[0].State != "running" {
		t.Fatal(nodes)
	}
}

func TestRemoteCreationAcknowledgesBeforeBootAndRetriesSameNode(t *testing.T) {
	d := &preparingDriver{testDriver: testDriver{name: "test"}, preparing: make(chan struct{}), resume: make(chan struct{}), failure: os.ErrPermission}
	h := newHost(t.TempDir(), d)
	cfg := registration{ID: hostspec.NewUUID()}
	must(t, files.PrivateDir(h.grantPath("")))
	must(t, files.WriteJSON(h.grantPath("host.json"), cfg))
	cmd := &rpc.Command{Request: hostspec.NewUUID(), Action: "create", Create: &rpc.CreateSpec{Name: "My node", Resources: hostspec.Resources{CPU: 2, RAMMiB: 2048, StorageMiB: 12288}}}
	type receipt struct{ NodeID, Request, Result string }
	run := func() receipt {
		id, err := h.acceptCreation(context.Background(), cfg.ID, cmd)
		if err != nil {
			return receipt{Result: "failed"}
		}
		return receipt{id, cmd.Request, "ok"}
	}
	cmd.ID = hostspec.NewUUID()
	if run().Result != "failed" {
		t.Fatal("client chose node UUID")
	}
	cmd.ID = ""
	first := run()
	if first.Result != "ok" || !hostspec.IsUUID(first.NodeID) || first.NodeID == first.Request {
		t.Fatal(first)
	}
	<-d.preparing
	if run() != first {
		t.Fatal("lost original reservation")
	}
	close(d.resume)
	h.creations.wg.Wait()
	h = newHost(h.root, d)
	must(t, h.restoreCreations())
	if run() != first || h.creationSnapshot()[first.NodeID].CreationError != "downloading" {
		t.Fatal("failed reservation lost")
	}
	d.failure = nil
	d.preparing = make(chan struct{})
	cmd.Request, cmd.Create = hostspec.NewUUID(), &rpc.CreateSpec{RetryNode: first.NodeID}
	if got := run(); got.Result != "ok" || got.NodeID != first.NodeID {
		t.Fatal(got)
	}
	h.creations.wg.Wait()
	if d.node.UUID != first.NodeID || d.node.Internet || d.node.Source != "" || d.node.Resources.RAMMiB != 2048 || len(h.creationSnapshot()) != 0 {
		t.Fatal(d.node)
	}
	h = newHost(h.root, d)
	must(t, h.restoreCreations())
	if run().NodeID != first.NodeID {
		t.Fatal("duplicate after reboot")
	}
}

func TestInterruptedCreationIsRetryableOnlyByOriginalRegistration(t *testing.T) {
	driver := &testDriver{name: "test"}
	h := newHost(t.TempDir(), driver)
	cfg := registration{ID: hostspec.NewUUID()}
	must(t, files.PrivateDir(h.grantPath("")))
	must(t, files.WriteJSON(h.grantPath("host.json"), cfg))
	op := local.Operation{Action: "create", Name: "Test"}
	m, err := h.newNode(op)
	must(t, err)
	c := reservation(m, op)
	c.Owner = cfg.ID
	c.Requests = []string{hostspec.NewUUID()}
	must(t, h.saveCreation(c))
	must(t, os.MkdirAll(m.path(), 0700))
	h = newHost(h.root, driver)
	must(t, h.restoreCreations())
	if h.creationSnapshot()[c.ID].CreationError != "interrupted" {
		t.Fatal("interruption missing")
	}
	retry := &rpc.Command{Request: hostspec.NewUUID(), Action: "create", Create: &rpc.CreateSpec{RetryNode: c.ID}}
	other := cfg
	other.ID = hostspec.NewUUID()
	must(t, files.WriteJSON(h.grantPath("host.json"), other))
	if len(h.creationSnapshot()) != 0 {
		t.Fatal("unregistered reservation leaked")
	}
	if _, err := h.acceptCreation(context.Background(), other.ID, retry); err == nil {
		t.Fatal("cross-registration retry")
	}
	must(t, files.WriteJSON(h.grantPath("host.json"), cfg))
	id, err := h.acceptCreation(context.Background(), cfg.ID, retry)
	must(t, err)
	h.creations.wg.Wait()
	if id != c.ID || driver.node.UUID != id || !files.Regular(m.path("provisioned")) {
		t.Fatal(id, driver.node)
	}
}
