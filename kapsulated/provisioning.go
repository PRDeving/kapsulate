package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

// A reservation precedes launcher.json and survives a lost acceptance receipt.
// No project path, image path or provider diagnostics go into the inventory.
type creationRecord struct {
	ID, Name, Project, Owner string
	Requests                 []string
	Resources                hostspec.Resources
	Internet                 bool
	Phase, Failure           string
}

type creationRegistry struct {
	sync.Mutex
	nodes map[string]creationRecord
	wg    sync.WaitGroup
}

func (h *host) creationDir() string { return filepath.Join(h.root, ".services", "creations") }

func (h *host) restoreCreations() error {
	entries, err := os.ReadDir(h.creationDir())
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if !strings.HasSuffix(entry.Name(), ".json") {
			continue
		}
		var c creationRecord
		if err := files.ReadJSON(filepath.Join(h.creationDir(), entry.Name()), &c); err != nil {
			return err
		}
		if !hostspec.IsUUID(c.ID) || c.ID+".json" != entry.Name() || !projectPattern.MatchString(c.Project) {
			return fmt.Errorf("invalid creation reservation")
		}
		// A crash between writing the readiness marker and recording completion
		// must never cause a second boot or a second node.
		dir := filepath.Join(h.root, c.Project, "host")
		if c.Phase != "" && (files.Regular(filepath.Join(dir, "provisioned")) ||
			c.Owner == "" && !files.Regular(filepath.Join(dir, "launcher.json"))) {
			c.Phase, c.Failure = "", ""
		} else if c.Phase != "" && c.Phase != "failed" {
			c.Phase, c.Failure = "failed", "interrupted"
		} else {
			if h.creations.nodes == nil {
				h.creations.nodes = make(map[string]creationRecord)
			}
			h.creations.nodes[c.ID] = c
			continue
		}
		if err := h.saveCreation(c); err != nil {
			return err
		}
	}
	return nil
}

// Caller holds creations.Lock or is restoring before serving any requests.
func (h *host) saveCreation(c creationRecord) error {
	path := filepath.Join(h.creationDir(), c.ID+".json")
	if c.Owner == "" && c.Phase == "" {
		delete(h.creations.nodes, c.ID)
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return err
		}
		return nil
	}
	// Keep only the retry identity after success. Launcher data is now authoritative.
	if c.Phase == "" {
		c = creationRecord{ID: c.ID, Project: c.Project, Owner: c.Owner, Requests: c.Requests}
	}
	if err := files.PrivateDir(filepath.Join(h.root, ".services")); err != nil {
		return err
	}
	if err := files.PrivateDir(h.creationDir()); err != nil {
		return err
	}
	if err := files.WriteJSON(path, c); err != nil {
		return err
	}
	if h.creations.nodes == nil {
		h.creations.nodes = make(map[string]creationRecord)
	}
	h.creations.nodes[c.ID] = c
	return nil
}

func reservation(m machine, op local.Operation) creationRecord {
	name := op.Name
	if name == "" {
		name = "node-" + m.UUID[:8]
	}
	return creationRecord{ID: m.UUID, Project: m.Project, Name: name, Resources: op.Resources.WithDefaults(hostspec.DefaultResources()), Internet: op.Internet != "off", Phase: "accepted"}
}

func (h *host) beginLocalCreation(m machine, op local.Operation) error {
	h.creations.Lock()
	defer h.creations.Unlock()
	if err := h.saveCreation(reservation(m, op)); err != nil {
		return err
	}
	h.notifyInventory()
	return nil
}

func (h *host) progress(id, phase string) {
	h.creations.Lock()
	defer h.creations.Unlock()
	c, ok := h.creations.nodes[id]
	if !ok || c.Phase == "" || c.Phase == "failed" || c.Phase == phase {
		return
	}
	c.Phase = phase
	h.creations.nodes[id] = c
	h.notifyInventory()
}

func (h *host) finishCreation(m machine) {
	h.creations.Lock()
	defer h.creations.Unlock()
	c, ok := h.creations.nodes[m.UUID]
	if !ok {
		return
	}
	if files.Regular(m.path("provisioned")) || c.Owner == "" && !files.Regular(m.path("launcher.json")) {
		c.Phase, c.Failure = "", ""
	} else {
		c.Failure = c.Phase
		if c.Failure == "accepted" {
			c.Failure = "preparing"
		}
		c.Phase = "failed"
	}
	if err := h.saveCreation(c); err != nil {
		fmt.Fprintln(os.Stderr, "Creation status:", err)
		h.creations.nodes[c.ID] = c
	}
	h.notifyInventory()
}

func (h *host) creationSnapshot() map[string]nodeStatus {
	h.creations.Lock()
	defer h.creations.Unlock()
	nodes := make(map[string]nodeStatus)
	cfg, _ := h.registration()
	for id, c := range h.creations.nodes {
		if c.Phase == "" || c.Owner != "" && c.Owner != cfg.ID {
			continue
		}
		nodes[id] = nodeStatus{ID: id, Name: c.Name, Resources: c.Resources, State: "unavailable", Provisioning: c.Phase, CreationError: c.Failure}
	}
	return nodes
}

// Manual recovery and destruction also end a failed creation.
func (h *host) forgetCreation(id string) {
	h.creations.Lock()
	defer h.creations.Unlock()
	if c, ok := h.creations.nodes[id]; ok && c.Phase == "failed" {
		c.Phase, c.Failure = "", ""
		if err := h.saveCreation(c); err != nil {
			fmt.Fprintln(os.Stderr, "Creation status:", err)
		}
	}
}
