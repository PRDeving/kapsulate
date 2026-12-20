package main

import (
	"context"
	"fmt"
	"os"
	"strings"
	"sync"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
)

type host struct {
	creations        creationRegistry
	pairing          sync.Mutex
	forwards         forwardRegistry
	power            powerManager
	channels         nodeChannels
	linkChanged      chan struct{}
	inventoryChanged chan struct{}
	root             string
	primary          string
	providers        map[string]provider.Provider
}

func newHost(root string, primary provider.Provider, others ...provider.Provider) *host {
	h := &host{
		root: root, primary: primary.Name(), providers: map[string]provider.Provider{},
		linkChanged: make(chan struct{}, 1), inventoryChanged: make(chan struct{}, 1),
	}
	for _, driver := range append([]provider.Provider{primary}, others...) {
		h.providers[driver.Name()] = driver
	}
	return h
}

func (h *host) instance(m machine) (provider.Instance, error) {
	driver, ok := h.providers[m.Provider]
	if !ok {
		return nil, fmt.Errorf("unknown node provider: %q", m.Provider)
	}
	return driver.Open(provider.Node{Record: m.record, Dir: m.path()}), nil
}

type streams struct {
	in, out, err *os.File
}

func (h *host) execute(ctx context.Context, op local.Operation, files []*os.File) error {
	if err := op.Validate(); err != nil {
		return err
	}
	stdio := streams{files[0], files[1], files[2]}
	if strings.HasPrefix(op.Action, "host-") {
		return h.manage(ctx, op, stdio)
	}
	switch op.Action {
	case "create", "destroy", "start", "stop", "restart", "resize", "forward", "unforward", "power":
		defer h.notifyInventory()
	}
	return h.node(ctx, op, stdio, "")
}

func (h *host) notifyInventory() {
	select {
	case h.inventoryChanged <- struct{}{}:
	default:
	}
}
