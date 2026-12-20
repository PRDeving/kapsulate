package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"sync"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

// Power intent belongs to the host. A stopped provider instance alone never
// authorizes an automatic start. WakeAt is an absolute UTC deadline.
type powerState struct {
	WakeOnDemand bool   `json:"wake_on_demand"`
	Policy       string `json:"policy"`
	IdleTimeout  string `json:"idle_timeout"`
	Sleeping     bool   `json:"sleeping"`
	WakeAt       int64  `json:"wake_at_ms,omitempty"`
}

func (m machine) powerState() (powerState, error) {
	p := powerState{Policy: "auto", IdleTimeout: "10m", WakeOnDemand: true}
	err := files.ReadJSON(m.path("power.json"), &p)
	if os.IsNotExist(err) {
		return p, nil
	}
	if err == nil {
		err = local.ValidatePower(p.Policy, p.IdleTimeout)
		if p.IdleTimeout == "" || p.WakeAt < 0 {
			err = errors.New("invalid power configuration")
		}
	}
	return p, err
}

func (m machine) clearSleep(p powerState) error {
	if !p.Sleeping {
		return nil
	}
	p.Sleeping, p.WakeAt = false, 0
	return files.WriteJSON(m.path("power.json"), p)
}

type powerManager struct {
	ctx      context.Context
	wg       sync.WaitGroup
	watchers sync.Map // UUID -> buffered change signal
}

func (p *powerManager) notify(id string) {
	if ch, ok := p.watchers.Load(id); ok {
		select {
		case ch.(chan struct{}) <- struct{}{}:
		default:
		}
	}
}

// One interruptible deadline per node. No provider polling for sleeping nodes,
// idle timers, or nodes that haven't reported activity.
func (h *host) trackPower(m machine) {
	ctx := h.power.ctx
	if ctx == nil {
		return
	}
	changed := make(chan struct{}, 1)
	if _, loaded := h.power.watchers.LoadOrStore(m.UUID, changed); loaded {
		return
	}
	h.power.wg.Add(1)
	go func() {
		defer h.power.wg.Done()
		defer h.power.watchers.Delete(m.UUID)
		for ctx.Err() == nil {
			delay, err := h.reconcilePower(ctx, m)
			if err != nil {
				if !files.Regular(m.path("launcher.json")) || m.load(m.UUID) != nil {
					return
				}
				fmt.Fprintln(os.Stderr, "Power", m.UUID, err)
				delay = 30 * time.Second
			}
			var alarm <-chan time.Time
			if delay > 0 {
				alarm = time.After(delay)
			}
			select {
			case <-ctx.Done():
				return
			case <-changed:
			case <-alarm:
			}
		}
	}()
}

func (h *host) reconcilePower(ctx context.Context, m machine) (time.Duration, error) {
	lock, err := files.LockDir(m.dir)
	if err != nil {
		return 0, err
	}
	defer lock.Close()
	if err = m.load(m.UUID); err != nil {
		return 0, err
	}
	p, err := m.powerState()
	if err != nil || p.Policy != "auto" || !files.Regular(m.path("provisioned")) {
		return 0, err
	}
	instance, err := h.instance(m)
	if err != nil {
		return 0, err
	}
	if p.Sleeping {
		// A crash during stop or start can leave an intent beside a live instance.
		if h.channels.lookup(m.UUID) != nil {
			state, err := instance.Status()
			if err != nil {
				return 0, err
			}
			if state == "running" && h.channels.healthy(m.UUID) {
				return time.Second, m.clearSleep(p)
			}
			if state != "stopped" && state != "paused" {
				return 5 * time.Second, nil
			}
		}
		if p.WakeAt == 0 {
			return 0, nil
		}
		if delay := time.Until(time.UnixMilli(p.WakeAt)); delay > 0 {
			return delay, nil
		}
		if err = h.wake(ctx, m, instance, p, os.Stderr); err != nil {
			return 0, err
		}
		return time.Second, nil
	}
	s := h.channels.lookup(m.UUID)
	if s == nil {
		return 0, nil
	}
	a, err := m.activity()
	if a.CommandsPending {
		return 5 * time.Second, nil
	}
	if err != nil || a.Epoch == "" {
		return 0, err
	}
	grace, _ := time.ParseDuration(p.IdleTimeout)
	last := max(a.IdleSince, s.lastUse.Load())
	if delay := time.Until(time.UnixMilli(last).Add(grace)); delay > 0 {
		return delay, nil
	}
	if !h.channels.healthy(m.UUID) || s.sessions.Load() > 0 {
		return 5 * time.Second, nil
	}
	if state, err := instance.Status(); err != nil || state != "running" {
		return 5 * time.Second, err
	}
	if prep, ok := instance.(provider.HibernatePreparer); ok {
		if next := a.next(); next != 0 && time.Until(time.UnixMilli(next)) <= 5*time.Second {
			return time.Second, nil
		}
		if err := prep.PrepareHibernate(ctx, s.authorizeSSH(ctx, io.Discard)); err != nil {
			return 0, fmt.Errorf("preparing hibernation: %w", err)
		}
	}
	// The lifecycle lock excludes concurrent CLI and BYOD operations. Verify the
	// same idle epoch after a fresh dispatch cycle, including all earlier events.
	if !s.confirmIdle(ctx, a.Epoch) {
		return 5 * time.Second, nil
	}
	current, err := m.activity()
	if err != nil || current.CommandsPending || current.Epoch != a.Epoch || !h.channels.healthy(m.UUID) {
		return time.Second, err
	}
	// Traffic on an existing socket can arrive during guest preparation.
	if delay := time.Until(time.UnixMilli(s.lastUse.Load()).Add(grace)); delay > 0 {
		return delay, nil
	}
	next := current.next()
	if next != 0 && time.Until(time.UnixMilli(next)) <= 5*time.Second {
		return time.Second, nil
	}
	return h.sleep(ctx, m, instance, p, next)
}

func (s *nodeStream) confirmIdle(ctx context.Context, epoch string) bool {
	ctx, cancel := context.WithTimeout(ctx, 12*time.Second)
	defer cancel()
	id, result, err := s.commands.submit(&rpc.Command{Action: &rpc.Command_CheckIdle{CheckIdle: epoch}})
	if err != nil {
		return false
	}
	defer s.commands.forget(id)
	e, err := waitCommand(ctx, id, result, s.done, io.Discard)
	return err == nil && e.Data["epoch"] == epoch && e.Data["ssh"] == "0"
}

func (h *host) sleep(ctx context.Context, m machine, instance provider.Instance, p powerState, next int64) (time.Duration, error) {
	// Store the reason and the deadline before the provider may cut the channel.
	p.Sleeping, p.WakeAt = true, next
	if err := files.WriteJSON(m.path("power.json"), p); err != nil {
		return 0, err
	}
	suspend := instance.Stop
	if saver, ok := instance.(provider.Hibernator); ok {
		suspend = saver.Hibernate
	}
	if err := suspend(ctx); err != nil {
		state, statusErr := instance.Status()
		if statusErr != nil {
			return 0, errors.Join(err, statusErr)
		}
		if state != "stopped" {
			return 0, errors.Join(err, m.clearSleep(p))
		}
	}
	h.channels.forget(m.UUID)
	h.notifyInventory()
	if next == 0 {
		return 0, nil
	}
	return max(time.Millisecond, time.Until(time.UnixMilli(next))), nil
}

func (h *host) wake(ctx context.Context, m machine, instance provider.Instance, p powerState, out io.Writer) error {
	return h.resume(ctx, m, instance, p, out, nil)
}

func (h *host) resume(ctx context.Context, m machine, instance provider.Instance, p powerState, out io.Writer, target *tunnel) error {
	if !p.Sleeping || p.Policy != "auto" {
		return nil
	}
	defer h.notifyInventory()
	if err := h.start(ctx, m, instance, out); err != nil {
		return err
	}
	// Docker inventory can lag the first runtime heartbeat. Keep advertising
	// the sleeping mapping until the requested service returns or times out.
	if target != nil && target.proxy != nil {
		wait, cancel := context.WithTimeout(ctx, 20*time.Second)
		defer cancel()
		for !target.matches(h.channels.read(m.UUID, "running", time.Now()).Services) {
			select {
			case <-wait.Done():
				return errors.Join(errors.New("service did not return after resume"), m.clearSleep(p))
			case <-time.After(250 * time.Millisecond):
			}
		}
	}
	return m.clearSleep(p)
}

func (m machine) configurePower(op local.Operation, p powerState, out io.Writer) error {
	if op.Policy != "" {
		p.Policy = op.Policy
		if op.WakeOnDemand != "" {
			p.WakeOnDemand = op.WakeOnDemand == "on"
		}
		if op.IdleTimeout != "" {
			p.IdleTimeout = op.IdleTimeout
		}
		if p.Policy != "auto" {
			p.Sleeping, p.WakeAt = false, 0
		}
		if err := files.WriteJSON(m.path("power.json"), p); err != nil {
			return err
		}
	}
	_, err := fmt.Fprintf(out, "%s · idle timeout %s · wake on demand %s\n", p.Policy, p.IdleTimeout, internetMode(p.WakeOnDemand))
	return err
}
