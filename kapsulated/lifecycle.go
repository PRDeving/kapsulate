package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func rejectMounts(path string) error {
	raw, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil {
		return err
	}
	decode := strings.NewReplacer("\\040", " ", "\\011", "\t", "\\012", "\n", "\\134", "\\")
	for _, line := range strings.Split(string(raw), "\n") {
		fields := strings.Fields(line)
		if len(fields) > 4 && files.Within(decode.Replace(fields[4]), path) {
			return errors.New("unmount the node volumes before removing it")
		}
	}
	return nil
}

func (m machine) destroy(ctx context.Context, instance provider.Instance, s streams) error {
	if err := rejectMounts(m.dir); err != nil {
		return err
	}
	if err := instance.Destroy(ctx, s.err); err != nil {
		return err
	}
	if err := rejectMounts(m.dir); err != nil {
		return err
	}
	if err := m.load(m.UUID); err != nil {
		return err
	}
	if err := os.RemoveAll(m.dir); err != nil {
		return err
	}
	fmt.Fprintln(s.out, "Node removed:", m.UUID)
	return nil
}

func (h *host) node(ctx context.Context, op local.Operation, s streams, owner string) error {
	return h.nodeCommand(ctx, op, s, owner, "")
}

func (h *host) nodeCommand(ctx context.Context, op local.Operation, s streams, owner, request string) error {
	allowed := op.Action == "send" && hostspec.IsUUID(request)
	switch op.Action {
	case "destroy", "restart", "power", "resize":
		allowed = hostspec.IsUUID(request)
	}
	if owner != "" && (!allowed && op.Action != "start" && op.Action != "stop" && op.Action != "forward" && op.Action != "unforward" || !hostspec.IsUUID(op.Target)) {
		return errors.New("unauthorized remote command")
	}
	switch op.Action {
	case "list", "status", "logs", "services":
		return h.inspect(ctx, op, s)
	}
	var m machine
	var err error
	if op.Action == "create" {
		m, err = h.newNode(op)
		if err == nil {
			err = files.PrivateDir(m.dir)
		}
	} else {
		m, err = h.resolve(op.Target)
	}
	if err != nil {
		return err
	}
	return h.runNode(ctx, m, op, s, owner, request)
}

func (h *host) runNode(ctx context.Context, m machine, op local.Operation, s streams, owner, request string) error {
	lock, err := files.LockDir(m.dir)
	if os.IsNotExist(err) {
		return errors.New("Node not registered. Run kapsulate node create")
	}
	if err != nil {
		return err
	}
	defer func() {
		if lock != nil {
			lock.Close()
		}
	}()
	expected := ""
	if hostspec.IsUUID(op.Target) {
		expected = op.Target
	}
	if op.Action == "create" && !files.Regular(m.path("launcher.json")) {
		if owner == "" {
			if err := h.beginLocalCreation(m, op); err != nil {
				return err
			}
			defer h.finishCreation(m)
		} else if err := h.authorize(owner, ""); err != nil {
			return err
		}
		h.progress(m.UUID, "preparing")
		if err := h.prepare(ctx, &m, op, s.err); err != nil {
			return err
		}
	} else if op.Image != "" {
		return errors.New("node already has a disk")
	}
	if err := m.load(expected); err != nil {
		return err
	}
	if op.Action == "create" && op.Name != "" && op.Name != m.Name {
		return fmt.Errorf("node already exists with the name %q", m.Name)
	}
	if op.Action == "create" && op.Internet != "" && op.Internet != internetMode(m.Internet) {
		return fmt.Errorf("node already exists. Run kapsulate node internet %s %s", m.UUID, op.Internet)
	}
	if op.Action == "create" && op.Resources.WithDefaults(m.Resources) != m.Resources {
		return errors.New("node already exists with different resources. Use node start to keep its configuration")
	}
	if owner != "" {
		// The host can be unregistered while the job waits for another operation.
		if err := h.authorize(owner, m.Source); err != nil {
			return err
		}
		if op.Action != "create" && !files.Regular(m.path("provisioned")) {
			return errors.New("node not ready")
		}
	}
	instance, err := h.instance(m)
	if err != nil {
		return err
	}
	h.trackPower(m)
	defer h.power.notify(m.UUID)
	if owner != "" && (op.Action == "forward" || op.Action == "unforward") {
		return h.serviceTunnel(ctx, m, op, s, owner)
	}
	p, err := m.powerState()
	if err != nil {
		return err
	}
	switch op.Action {
	case "power":
		return m.configurePower(op, p, s.out)
	case "send", "ssh", "forward":
		if p.Sleeping && !p.WakeOnDemand {
			return fmt.Errorf("wake on demand disabled. Run kapsulate node start %s", m.UUID)
		}
		if err = h.wake(ctx, m, instance, p, s.err); err != nil {
			return err
		}
		if active := h.channels.lookup(m.UUID); active != nil {
			active.lastUse.Store(time.Now().UnixMilli())
			if op.Action == "ssh" {
				active.sessions.Add(1)
				defer func() { active.lastUse.Store(time.Now().UnixMilli()); active.sessions.Add(-1) }()
			}
		}
	}
	switch op.Action {
	case "forward", "unforward", "ports":
		return h.portOperation(ctx, m, op, s, owner)
	case "internet":
		return m.internet(instance, op.Internet, s.out)
	case "resize":
		return h.resize(ctx, m, instance, op, s)
	case "restart":
		if err := h.clearForwards(m); err != nil {
			return err
		}
		if err := instance.Stop(ctx); err != nil {
			return err
		}
		h.channels.forget(m.UUID)
		fallthrough
	case "create", "start":
		if err = h.start(ctx, m, instance, s.err); err != nil {
			return err
		}
		if op.Action == "create" {
			fmt.Fprintln(s.out, "UUID:", m.UUID)
			fmt.Fprintln(s.out, "Name:", m.Name)
		}
		if err = m.clearSleep(p); err != nil {
			return err
		}
		description := "Private directory at /project"
		switch m.Mode {
		case "fs":
			description = "Shared directory mounted at /project from " + m.Source
		}
		fmt.Fprintf(s.out, "Kapsulate: %s (%s)\n%s\nSSH: kapsulate node ssh %s\n", m.Project, m.Provider, description, m.UUID)
		return nil
	case "destroy":
		if err := m.destroy(ctx, instance, s); err != nil {
			return err
		}
		h.forgetCreation(m.UUID)
		h.forwards.close(m.UUID)
		h.channels.forget(m.UUID)
		return nil
	case "stop":
		if err := h.clearForwards(m); err != nil {
			return err
		}
		if err = m.clearSleep(p); err != nil {
			return err
		}
		if err = instance.Stop(ctx); err != nil {
			return err
		}
		h.channels.forget(m.UUID)
		fmt.Fprintln(s.out, "Node stopped. Disk preserved.")
	case "ssh", "send":
		status, err := instance.Status()
		if err != nil {
			return err
		}
		if status != "running" {
			return fmt.Errorf("node stopped or paused. Run kapsulate node start %s", m.UUID)
		}
		if op.Action == "send" {
			if _, ok := instance.(provider.ChannelSource); !ok {
				return errors.New("provider does not support gRPC commands")
			}
			active := h.channels.lookup(m.UUID)
			if active == nil {
				return errors.New("node channel unavailable")
			}
			if owner != "" {
				// Waking the VM may have taken long enough for the user to unlink.
				if err := h.authorize(owner, m.Source); err != nil {
					return err
				}
				return active.commands.sendRemote(request, op.Message)
			}
			id, result, err := active.commands.enqueue(op.Message)
			if err != nil {
				return err
			}
			lock.Close()
			lock = nil
			defer active.commands.forget(id)
			ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
			defer cancel()
			event, err := waitCommand(ctx, id, result, active.done, s.err)
			if err != nil {
				return err
			}
			_, err = fmt.Fprintln(s.out, event.Data["result"])
			return err
		}
		if !h.channels.healthy(m.UUID) {
			return errors.New("no recent telemetry from an active runtime on this node")
		}
		active := h.channels.lookup(m.UUID)
		if active == nil {
			return errors.New("node channel unavailable")
		}
		// Don't hold the lifecycle lock during an interactive SSH session.
		lock.Close()
		lock = nil
		return instance.SSH(ctx, active.authorizeSSH(ctx, s.err), s.in, s.out, s.err)
	default:
		return errors.New("invalid node operation")
	}
	return nil
}

func (h *host) prepare(ctx context.Context, m *machine, op local.Operation, out io.Writer) error {
	entries, err := os.ReadDir(m.dir)
	if err != nil {
		return err
	}
	if len(entries) != 0 {
		return errors.New("directory contains unregistered data")
	}
	m.Name = op.Name
	m.Internet = op.Internet != "off"
	m.Resources = op.Resources.WithDefaults(hostspec.DefaultResources())
	instance, err := h.instance(*m)
	if err != nil {
		return err
	}
	if err = os.Mkdir(m.path(), 0700); err != nil {
		return err
	}
	if err = instance.Prepare(ctx, provider.Options{Image: op.Image, Progress: func(phase string) { h.progress(m.UUID, phase) }}, out); err == nil {
		err = files.WriteJSON(m.path("launcher.json"), m.record)
	}
	if err != nil {
		os.RemoveAll(m.dir)
		return err
	}
	return nil
}

func (m machine) internet(instance provider.Instance, mode string, out io.Writer) error {
	if mode == "" {
		_, err := fmt.Fprintln(out, internetMode(m.Internet))
		return err
	}
	enabled := mode == "on"
	// Stage the registry before touching a running node. Reapply even the
	// current setting so a retry can recover from a lost QMP reply.
	updated := m.record
	updated.Internet = enabled
	staged := m.path("internet.json")
	if err := files.WriteJSON(staged, updated); err != nil {
		return err
	}
	defer os.Remove(staged)
	state, err := instance.Status()
	if err != nil {
		return err
	}
	if state != "stopped" {
		if err := instance.SetInternet(enabled); err != nil {
			return fmt.Errorf("could not confirm internet access setting %s: %w", mode, err)
		}
	}
	if err := os.Rename(staged, m.path("launcher.json")); err != nil {
		if state != "stopped" && enabled && !m.Internet {
			if rollback := instance.SetInternet(false); rollback != nil {
				return fmt.Errorf("could not save internet settings (%v) or disconnect again: %w", err, rollback)
			}
		}
		return fmt.Errorf("could not save the change. Repeat node internet %s %s: %w", m.UUID, mode, err)
	}
	_, err = fmt.Fprintln(out, mode)
	return err
}

func (h *host) resize(ctx context.Context, m machine, instance provider.Instance, op local.Operation, s streams) error {
	next := op.Resources.WithDefaults(m.Resources)
	if err := next.Validate(); err != nil {
		return err
	}
	if next.StorageMiB < m.Resources.StorageMiB {
		return errors.New("shrinking the disk is not supported")
	}
	if next == m.Resources {
		return printResources(s.out, next)
	}
	status, err := instance.Status()
	if err != nil {
		return err
	}
	switch status {
	case "running":
		if !op.Restart {
			return errors.New("stop the node or use --restart to apply the changes and restart it")
		}
	case "stopped":
	default:
		return fmt.Errorf("cannot change resources in state %s", status)
	}
	// Stage the full registry update before making an irreversible disk change.
	updated := m.record
	updated.Resources = next
	staged := m.path("resize.json")
	if err := files.WriteJSON(staged, updated); err != nil {
		return err
	}
	defer os.Remove(staged)
	if status == "running" {
		if err := h.clearForwards(m); err != nil {
			return err
		}
		if err := instance.Stop(ctx); err != nil {
			return err
		}
	}
	h.channels.forget(m.UUID)
	if err := instance.Resize(ctx, next, s.err); err != nil {
		return fmt.Errorf("node remains stopped. Could not resize: %w", err)
	}
	if err := os.Rename(staged, m.path("launcher.json")); err != nil {
		return fmt.Errorf("could not save configuration. Repeat the same resize while the node is stopped: %w", err)
	}
	if status == "running" {
		m.record = updated
		resized, err := h.instance(m)
		if err != nil {
			return err
		}
		if err := h.start(ctx, m, resized, s.err); err != nil {
			return fmt.Errorf("resources updated. Startup failed: %w", err)
		}
	}
	return printResources(s.out, next)
}

func (h *host) start(ctx context.Context, m machine, instance provider.Instance, out io.Writer) error {
	// Listen before starting the VM. The node prepares its own project before reporting readiness.
	if source, ok := instance.(provider.ChannelSource); ok {
		if err := h.channels.watch(ctx, m.UUID, m.Resources, source, m.path()); err != nil {
			return fmt.Errorf("could not open gRPC channel for %s: %w", m.UUID, err)
		}
	}
	h.progress(m.UUID, "starting")
	if err := instance.Start(ctx, out); err != nil {
		if state, statusErr := instance.Status(); statusErr == nil && state == "stopped" {
			h.channels.forget(m.UUID)
		}
		return fmt.Errorf("node %s: %w", m.UUID, err)
	}
	first := !files.Regular(m.path("provisioned"))
	if _, ok := instance.(provider.ChannelSource); ok {
		h.progress(m.UUID, "configuring")
		if err := h.awaitRuntime(ctx, m); err != nil {
			return fmt.Errorf("node %s: %w", m.UUID, err)
		}
	}
	// A restored runtime can retain the idle epoch from before hibernation.
	// Give it a full grace period to process missed deadlines.
	if active := h.channels.lookup(m.UUID); active != nil {
		active.lastUse.Store(time.Now().UnixMilli())
	}
	if first {
		if err := files.WritePrivate(m.path("provisioned"), nil); err != nil {
			return err
		}
		h.forgetCreation(m.UUID)
	}
	return nil
}

func (h *host) awaitRuntime(ctx context.Context, m machine) error {
	s := h.channels.lookup(m.UUID)
	if s == nil {
		return errors.New("node channel unavailable")
	}
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	tick := time.NewTicker(200 * time.Millisecond)
	defer tick.Stop()
	for !h.channels.healthy(m.UUID) {
		if s.auth != nil && s.auth.Enrolled() {
			h.progress(m.UUID, "waiting_runtime")
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("no telemetry from an active runtime: %w", ctx.Err())
		case <-s.done:
			return errors.New("node channel closed during startup")
		case <-tick.C:
		}
	}
	return nil
}
