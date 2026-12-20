package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"

	"github.com/PRDeving/kapsulate/internal/local"
	rpc "github.com/PRDeving/kapsulate/pkg/delegation"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

// A create is addressed to this host, never to a user-supplied path or UUID.
// A retry can only reuse this registration's own failed, private reservation.
func (h *host) acceptCreation(ctx context.Context, owner string, cmd *rpc.Command) (string, error) {
	invalid := errors.New("invalid creation request")
	spec := cmd.Create
	if cmd.Resources != (hostspec.Resources{}) || cmd.Restart || cmd.Policy != "" || cmd.Idle != "" || cmd.Wake != "" || cmd.Action != "create" || spec == nil || cmd.ID != "" || cmd.Message != "" || cmd.Port != 0 || cmd.LocalPort != nil || !hostspec.IsUUID(cmd.Request) {
		return "", invalid
	}
	if err := h.authorize(owner, ""); err != nil {
		return "", err
	}
	h.creations.Lock()
	defer h.creations.Unlock()
	for _, prev := range h.creations.nodes {
		if prev.Owner == owner && slices.Contains(prev.Requests, cmd.Request) {
			return prev.ID, nil
		}
	}

	op := local.Operation{Action: "create", Name: spec.Name, Internet: internetMode(spec.Internet),
		Resources: spec.Resources}
	var m machine
	var c creationRecord
	var err error
	if spec.RetryNode != "" {
		c = h.creations.nodes[spec.RetryNode]
		if *spec != (rpc.CreateSpec{RetryNode: spec.RetryNode}) || c.Owner != owner || c.Phase != "failed" {
			return "", invalid
		}
		op.Name, op.Internet, op.Resources = c.Name, internetMode(c.Internet), c.Resources
		m, err = h.registered("", c.ID)
		m.Mode = "empty"
		if err != nil || m.Project != c.Project || files.Regular(m.path("provisioned")) {
			return "", invalid
		}
		if c.Failure == "interrupted" && files.Directory(m.path()) && !files.Regular(m.path("launcher.json")) {
			// Isolate an interrupted prepare without deleting any unregistered data.
			if err := os.Rename(m.dir, m.dir+".interrupted-"+cmd.Request); err != nil {
				return "", err
			}
		}
	} else {
		if !hostspec.ValidName(op.Name) || strings.TrimSpace(op.Name) != op.Name || op.Resources.CPU <= 0 || op.Resources.RAMMiB <= 0 || op.Resources.StorageMiB < 12*1024 || op.Validate() != nil {
			return "", invalid
		}
		m, err = h.newNode(op)
		if err != nil {
			return "", err
		}
		c = reservation(m, op)
	}
	c.Owner, c.Phase, c.Failure = owner, "accepted", ""
	c.Requests = append(c.Requests, cmd.Request)
	if err := h.saveCreation(c); err != nil {
		return "", err
	}
	h.notifyInventory()
	h.creations.wg.Add(1)
	go func() {
		defer h.creations.wg.Done()
		defer h.finishCreation(m)
		err := files.PrivateDir(m.dir)
		if err == nil {
			err = h.runNode(ctx, m, op, streams{os.Stdin, os.Stdout, os.Stderr}, owner, cmd.Request)
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, "Remote creation", m.UUID, err)
		}
	}()
	return m.UUID, nil
}
