package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func powerFixture(t *testing.T) (*host, machine, *testDriver) {
	t.Helper()
	root := t.TempDir()
	driver := &testDriver{name: "external"}
	h := newHost(filepath.Join(root, "state"), driver)
	m := fixtureMachine(t, h, filepath.Join(root, "project"), hostspec.NewUUID())
	return h, m, driver
}

func TestActivityProjectionAndReplay(t *testing.T) {
	_, m, _ := powerFixture(t)
	path := m.path("events.db")
	epoch := hostspec.NewUUID()
	var seq int64
	add := func(kind string, data map[string]string) nodeEvent {
		seq++
		return nodeEvent{Source: "runtime", Kind: kind, Seq: seq, Timestamp: 1, Data: data}
	}
	events := []nodeEvent{
		add("monitor.scheduled", map[string]string{"monitor": "m", "hook": "one", "next_run_ms": "300"}),
		add("monitor.scheduled", map[string]string{"monitor": "m", "hook": "two", "next_run_ms": "100"}),
		add("runtime.idle", map[string]string{"epoch": epoch, "retry_at_ms": "200"}),
	}
	must(t, storeEvents(path, m.UUID, events))
	a, err := m.activity()
	must(t, err)
	if a.Epoch != epoch || a.IdleSince <= 1 || a.next() != 100 {
		t.Fatal(a)
	}
	must(t, storeEvents(path, m.UUID, events))
	must(t, storeEvents(path, m.UUID, []nodeEvent{add("monitor.unscheduled", map[string]string{"monitor": "m", "hook": "two"})}))
	b, err := m.activity()
	must(t, err)
	if b.next() != 200 || b.IdleSince != a.IdleSince {
		t.Fatal(b)
	}
	must(t, storeEvents(path, m.UUID, []nodeEvent{add("runtime.busy", nil)}))
	b, err = m.activity()
	must(t, err)
	if b.Epoch != "" || b.next() != 300 {
		t.Fatal(b)
	}
	must(t, storeEvents(path, m.UUID, []nodeEvent{add("monitor.reset", nil)}))
	b, err = m.activity()
	must(t, err)
	if b.next() != 0 {
		t.Fatal(b)
	}
}

func TestWakeAfterDaemonRestartAndManualOverride(t *testing.T) {
	for _, test := range []string{"due", "manual", "later", "no deadline", "ssh", "send", "forward"} {
		t.Run(test, func(t *testing.T) {
			h, m, d := powerFixture(t)
			ctx := context.Background()
			p, err := m.powerState()
			must(t, err)
			if p.Policy != "auto" || p.IdleTimeout != "10m" {
				t.Fatal(p)
			}
			at := time.Now().Add(-time.Minute).UnixMilli()
			if test == "later" {
				at = time.Now().Add(time.Hour).UnixMilli()
			}
			if test == "no deadline" {
				at = 0
			}
			_, err = h.sleep(ctx, m, d, p, at)
			must(t, err)
			d.status = "stopped"
			h = newHost(h.root, d)
			if got := h.info(m); got.State != "sleeping" || got.Power.WakeAt != at {
				t.Fatal(got)
			}
			snapshot, err := h.snapshot()
			must(t, err)
			item := snapshot["nodes"].([]nodeStatus)[0]
			if item.State != "sleeping" {
				t.Fatal(item)
			}
			d.calls = nil
			switch test {
			case "ssh", "send", "forward":
				// This driver doesn't expose gRPC. The start must precede the channel error.
				err = h.node(ctx, local.Operation{Action: test, Target: m.UUID, Message: "test", Ports: "80"}, streams{err: os.Stderr}, "")
				if err == nil || len(d.calls) == 0 || d.calls[0] != "start" {
					t.Fatal(d.calls, err)
				}
				return
			case "manual":
				must(t, h.node(ctx, local.Operation{Action: "stop", Target: m.UUID}, streams{out: os.Stdout}, ""))
				if h.info(m).State != "stopped" {
					t.Fatal("manual stop lost")
				}
				if err = h.node(ctx, local.Operation{Action: "send", Target: m.UUID, Message: "test"}, streams{}, ""); err == nil {
					t.Fatal("accepted send")
				}
			}
			delay, err := h.reconcilePower(ctx, m)
			must(t, err)
			if (test == "due") != strings.Contains(strings.Join(d.calls, ","), "start") {
				t.Fatal(d.calls)
			}
			if test == "later" && delay < 59*time.Minute {
				t.Fatal(delay)
			}
			if test == "no deadline" && delay != 0 {
				t.Fatal(delay)
			}
		})
	}
}

func TestNoSleepWithoutCurrentEvidence(t *testing.T) {
	h, m, d := powerFixture(t)
	h.channels.streams = map[string]*nodeStream{m.UUID: {}}
	ctx := context.Background()
	delay, err := h.reconcilePower(ctx, m)
	must(t, err)
	if delay != 0 || len(d.calls) != 0 {
		t.Fatal(delay, d.calls)
	}
	must(t, storeEvents(m.path("events.db"), m.UUID, []nodeEvent{{Seq: 1, Source: "runtime", Kind: "runtime.idle", Data: map[string]string{"epoch": hostspec.NewUUID()}}}))
	delay, err = h.reconcilePower(ctx, m)
	must(t, err)
	if delay < 9*time.Minute || len(d.calls) != 0 {
		t.Fatal(delay, d.calls)
	}
	must(t, files.WriteJSON(m.path("power.json"), powerState{Policy: "always-on", IdleTimeout: "10m"}))
	delay, err = h.reconcilePower(ctx, m)
	must(t, err)
	if delay != 0 || len(d.calls) != 0 {
		t.Fatal(delay, d.calls)
	}
}

type sleepDriver struct {
	*testDriver
	failure error
}

func (d sleepDriver) Hibernate(context.Context) error {
	d.call("hibernate")
	return d.failure
}

func TestIdleUsesProviderCapabilityOnlyForAutomaticSleep(t *testing.T) {
	for _, test := range []string{"supported", "unsupported", "failed"} {
		t.Run(test, func(t *testing.T) {
			h, m, d := powerFixture(t)
			p, err := m.powerState()
			must(t, err)
			var instance provider.Instance = d
			var failure error
			want := "hibernate"
			if test == "unsupported" {
				want = "stop"
			} else {
				if test == "failed" {
					failure = errors.New("snapshot failed")
					want = "hibernate,status"
				}
				instance = sleepDriver{d, failure}
			}
			_, err = h.sleep(context.Background(), m, instance, p, 123)
			if !errors.Is(err, failure) || strings.Join(d.calls, ",") != want {
				t.Fatal(err, d.calls)
			}
			stored, err := m.powerState()
			must(t, err)
			if stored.Sleeping != (failure == nil) || stored.Sleeping != (stored.WakeAt == 123) {
				t.Fatal(stored)
			}
		})
	}
}

func (d sleepDriver) Open(n provider.Node) provider.Instance {
	d.node = n
	return d
}

func TestExplicitLifecycleBypassesHibernation(t *testing.T) {
	h, m, d := powerFixture(t)
	h.providers[m.Provider] = sleepDriver{testDriver: d}
	out, err := os.OpenFile(os.DevNull, os.O_WRONLY, 0)
	must(t, err)
	defer out.Close()
	for _, action := range []string{"stop", "restart"} {
		d.calls = nil
		must(t, h.node(context.Background(), local.Operation{Action: action, Target: m.UUID}, streams{out: out, err: out}, ""))
		want := "stop"
		if action == "restart" {
			want = "stop,start"
		}
		if strings.Join(d.calls, ",") != want {
			t.Fatal(action, d.calls)
		}
	}
}
