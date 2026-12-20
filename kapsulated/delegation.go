package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/PRDeving/kapsulate/pkg/delegation"
	"google.golang.org/protobuf/proto"
	"io"
	"os"
	"path/filepath"
	"slices"
	"sort"

	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

type nodeStatus struct {
	Provisioning     string `json:"provisioning,omitempty"`
	CreationError    string `json:"creation_error,omitempty"`
	journal          string
	Metrics          []byte             `json:"metrics,omitempty"`
	SleepingServices *serviceInventory  `json:"sleeping_services,omitempty"`
	WakeDisabled     bool               `json:"wake_disabled,omitempty"`
	ID               string             `json:"id"`
	Name             string             `json:"name"`
	State            string             `json:"state"`
	Resources        hostspec.Resources `json:"resources"`
	Usage            *usage             `json:"usage,omitempty"`
}
type job = delegation.Command
type registration = delegation.Link

func (h *host) grantPath(name string) string { return filepath.Join(h.root, ".delegation", name) }

// Wake a disconnected daemon or invalidate the current stream.
func (h *host) notifyLinkChange() {
	select {
	case h.linkChanged <- struct{}{}:
	default:
	}
}

func (h *host) registration() (registration, error) {
	var cfg registration
	if !files.Directory(h.grantPath("")) {
		return cfg, os.ErrNotExist
	}
	if err := files.ReadJSON(h.grantPath("host.json"), &cfg); err != nil {
		return cfg, err
	}
	if !hostspec.IsUUID(cfg.ID) {
		return cfg, errors.New("invalid host registration")
	}
	return cfg, nil
}

func (h *host) manage(ctx context.Context, op local.Operation, s streams) error {
	if op.Action == "host-status" && !files.Directory(h.grantPath("")) {
		return unlinked(s.out)
	}
	if err := files.PrivateDir(h.grantPath("")); err != nil {
		return err
	}
	lock, err := files.LockDir(h.grantPath(""))
	if err != nil {
		return err
	}
	defer lock.Close()
	cfg, err := h.registration()
	if err != nil && !os.IsNotExist(err) {
		return err
	}
	if os.IsNotExist(err) {
		if op.Action == "host-status" {
			return unlinked(s.out)
		}
		return errors.New("host not linked. Run kapsulate host register")
	}
	switch op.Action {
	case "host-status":
		status, err := h.snapshot()
		if err != nil {
			return err
		}
		status["name"], status["id"] = cfg.Name, cfg.ID
		enc := json.NewEncoder(s.out)
		enc.SetIndent("", "  ")
		return enc.Encode(status)
	case "host-unregister":
		if err := h.unlinkHost(); err != nil {
			return err
		}
		ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
		defer cancel()
		if err := h.removeAgentLink(ctx, cfg.ID); err != nil {
			fmt.Fprintln(s.err, "Local link removed. Kapsulate Cloud did not confirm removal. Revoke the following host in the dashboard", cfg.ID)
			return nil
		}
		fmt.Fprintln(s.out, "Host unlinked:", cfg.ID)
		return nil
	default:
		return errors.New("host operation not allowed")
	}
}

// Caller holds the registration directory lock.
func (h *host) unlinkHost() error {
	if err := os.Remove(h.grantPath("host.json")); err != nil {
		return err
	}
	h.notifyLinkChange()
	return nil
}

func (h *host) unlinkRevoked(owner string) error {
	lock, err := files.LockDir(h.grantPath(""))
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := h.authorize(owner, ""); err != nil {
		return err
	}
	return h.unlinkHost()
}

func unlinked(out io.Writer) error {
	_, err := fmt.Fprintln(out, "Host not linked")
	return err
}

// Only report node infrastructure. Host hardware stays out of the snapshot.
func (h *host) snapshot() (map[string]any, error) {
	progress := h.creationSnapshot()
	inventory, err := h.inventory(os.Stderr)
	if err != nil {
		return nil, err
	}
	nodes := make([]nodeStatus, 0, len(inventory))
	for _, n := range inventory {
		if p, ok := progress[n.UUID]; ok {
			delete(progress, n.UUID)
			if !n.Provisioned {
				nodes = append(nodes, p)
				continue
			}
		}
		state := n.State
		if !n.Provisioned {
			state = "unavailable"
		}
		status := nodeStatus{journal: filepath.Join(h.root, n.Project, "host", "events.db"), ID: n.UUID, Name: n.Name, State: state, Resources: n.Resources}
		if state == "sleeping" || n.Power.Sleeping && (state == "paused" || state == "running" || state == "unavailable") {
			status.State = "sleeping"
			status.WakeDisabled = !n.Power.WakeOnDemand || n.Power.Policy != "auto"
			status.SleepingServices = h.savedServices(n.UUID)
		} else if state == "running" && n.Usage.AgeSeconds != nil {
			status.Usage = &n.Usage
			if n.Usage.metrics != nil {
				status.Metrics, err = proto.Marshal(n.Usage.metrics)
				if err != nil {
					return nil, err
				}
			}
			// Compose projects often derive from directory names. Keep them local.
			if inv := status.Usage.Services; inv != nil {
				for i := range inv.Entries {
					inv.Entries[i].Project = ""
				}
			}
		}
		nodes = append(nodes, status)
	}
	for _, p := range progress {
		nodes = append(nodes, p)
	}
	sort.Slice(nodes, func(i, j int) bool { return nodes[i].ID < nodes[j].ID })
	return map[string]any{"nodes": nodes}, nil
}

func (h *host) perform(ctx context.Context, owner string, j job) error {
	if !hostspec.IsUUID(j.ID) || (j.Action != "send" && j.Message != "") {
		return errors.New("command not allowed")
	}
	if err := h.authorize(owner, ""); err != nil {
		return err
	}
	op := local.Operation{Action: j.Action, Target: j.ID, Message: j.Message, Resources: j.Resources, Restart: j.Restart, Policy: j.Policy, IdleTimeout: j.Idle, WakeOnDemand: j.Wake}
	if j.Create != nil || j.Action == "power" && j.Policy == "" || j.Action != "forward" && j.Action != "unforward" && (j.Port != 0 || j.LocalPort != nil) {
		return errors.New("invalid parameters")
	}
	if j.Action == "send" {
		if !hostspec.IsUUID(j.Request) || j.Port != 0 || j.LocalPort != nil || op.Validate() != nil {
			return errors.New("invalid submission")
		}
	}
	if j.Action == "forward" || j.Action == "unforward" {
		localPort := j.Port
		if j.LocalPort != nil {
			localPort = *j.LocalPort
		} else if j.Action == "unforward" {
			return errors.New("missing local tunnel port")
		}
		op.Ports = fmt.Sprintf("%d:%d", localPort, j.Port)
	}
	check := op
	if check.Action == "unforward" {
		check.Action = "forward"
	}
	if err := check.Validate(); err != nil {
		return err
	}
	return h.nodeCommand(ctx, op, streams{os.Stdin, os.Stdout, os.Stderr}, owner, j.Request)
}

func (h *host) authorize(owner, expectedSource string) error {
	cfg, err := h.registration()
	if err != nil {
		return err
	}
	if owner == "" || cfg.ID != owner {
		return errors.New("unauthorized host")
	}
	if expectedSource == "" {
		return nil
	}
	source, err := filepath.EvalSymlinks(expectedSource)
	if err != nil && !os.IsNotExist(err) || err == nil && source != expectedSource {
		return errors.New("VM source changed")
	}
	return nil
}

// Called with the lifecycle lock held. Both remote actions specify the
// complete pair so a stale close cannot revoke another service's listener.
func (h *host) serviceTunnel(ctx context.Context, m machine, op local.Operation, stdio streams, owner string) error {
	ports, err := (local.Operation{Action: "forward", Ports: op.Ports}).PortMappings()
	if err != nil || len(ports) != 1 {
		return errors.New("invalid service ports")
	}
	pair := ports[0]
	if op.Action == "unforward" {
		t := h.forwards.find(m.UUID, pair.Local)
		if t == nil || t.Remote != pair.Remote {
			return errors.New("requested tunnel is no longer active")
		}
		op.Ports = fmt.Sprint(pair.Local)
		return h.portOperation(ctx, m, op, stdio, owner)
	}
	n := h.info(m)
	if !n.Connected || n.Usage.RuntimeActive == nil || !*n.Usage.RuntimeActive || n.Usage.Services == nil {
		return errors.New("a recent inventory and a connected node are required")
	}
	for _, svc := range n.Usage.Services.Entries {
		if svc.Port != pair.Remote || !svc.Loopback {
			continue
		}
		active := slices.Contains(svc.Forwarded, pair.Local)
		if active {
			return nil
		} else if len(svc.Forwarded) > 0 {
			return errors.New("service already has another tunnel")
		}
		return h.portOperation(ctx, m, op, stdio, owner)
	}
	return errors.New("service unavailable for forwarding")
}
