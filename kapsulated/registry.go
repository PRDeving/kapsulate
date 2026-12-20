package main

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

type record = provider.Record

type machine struct {
	record
	dir string
}

func (m machine) path(parts ...string) string {
	return filepath.Join(m.dir, "host", filepath.Join(parts...))
}

var invalidSlug = regexp.MustCompile("[^a-z0-9_-]+")
var projectPattern = regexp.MustCompile("^([a-z][a-z0-9_-]*-[0-9a-f]{10}|node-[0-9a-f]{32})$")

func projectID(source string) string {
	name := strings.Trim(invalidSlug.ReplaceAllString(strings.ToLower(filepath.Base(source)), "-"), "-_")
	name = name[:min(len(name), 24)]
	if name == "" || name[0] < 'a' || name[0] > 'z' {
		name = "project-" + name[:min(len(name), 16)]
	}
	sum := sha256.Sum256([]byte(source))
	return fmt.Sprintf("%s-%x", name, sum[:5])
}

func (h *host) project(source string) (machine, error) {
	if !filepath.IsAbs(source) || filepath.Clean(source) != source || strings.ContainsAny(source, "\x00\n\r") || files.Within(source, h.root) || files.Within(h.root, source) {
		return machine{}, errors.New("the project and the Kapsulate registry must be separate directories with neither inside the other")
	}
	id := projectID(source)
	return machine{record: record{Source: source, Project: id, Provider: h.primary}, dir: filepath.Join(h.root, id)}, nil
}

// Only filesystem shares have a host path. Private nodes use their own UUID.
func (h *host) registered(source, id string) (machine, error) {
	if source != "" {
		return h.project(source)
	}
	if !hostspec.IsUUID(id) {
		return machine{}, errors.New("Invalid node UUID")
	}
	project := "node-" + strings.ReplaceAll(id, "-", "")
	return machine{record: record{UUID: id, Project: project, Provider: h.primary}, dir: filepath.Join(h.root, project)}, nil
}

func (h *host) newNode(op local.Operation) (machine, error) {
	if op.FS != "" {
		m, err := h.resolve(op.FS)
		if err != nil {
			return machine{}, err
		}
		if !files.Directory(m.Source) {
			return machine{}, errors.New("--fs requires an existing directory")
		}
		m.Mode = "fs"
		m.UUID = hostspec.NewUUID()
		return m, nil
	}
	m, err := h.registered("", hostspec.NewUUID())
	m.Mode = "empty"
	return m, err
}

func (m *machine) load(expected string) error {
	if !files.Directory(m.dir) || !files.Directory(m.path()) {
		return errors.New("Node not registered. Run kapsulate node create")
	}
	var r record
	if err := files.ReadJSON(m.path("launcher.json"), &r); err != nil {
		return err
	}
	if r.Provider == "" || r.Source != m.Source || r.Project != m.Project || !hostspec.IsUUID(r.UUID) {
		return errors.New("inconsistent node record")
	}
	if r.Name == "" {
		r.Name = "node-" + r.UUID[:8]
	} else if !hostspec.ValidName(r.Name) {
		return errors.New("invalid node name")
	}
	switch r.Mode {
	case "fs":
		if r.Source == "" {
			return errors.New("missing node source")
		}
	case "empty":
		if r.Source != "" || r.UUID != m.UUID {
			return errors.New("inconsistent private node identity")
		}
	default:
		return errors.New("unknown node mode")
	}
	if expected != "" && expected != r.UUID {
		return errors.New("node UUID changed")
	}
	if r.Resources.CPU == 0 || r.Resources.RAMMiB == 0 || r.Resources.StorageMiB == 0 {
		return errors.New("missing resources in the node registry")
	}
	if err := r.Resources.Validate(); err != nil {
		return fmt.Errorf("invalid node resources: %w", err)
	}
	m.record = r
	return nil
}

func (h *host) resolve(target string) (machine, error) {
	if !hostspec.IsUUID(target) {
		source, err := filepath.EvalSymlinks(target)
		if os.IsNotExist(err) {
			source = target
		} else if err != nil {
			return machine{}, err
		}
		return h.project(source)
	}
	var match machine
	err := h.records(func(name string, r record) error {
		if r.UUID != target {
			return nil
		}
		if match.dir != "" {
			return errors.New("Duplicate UUID in the local registry")
		}
		m, err := h.registered(r.Source, r.UUID)
		if err != nil || m.Project != name {
			return errors.New("inconsistent node record")
		}
		m.UUID = r.UUID
		match = m
		return nil
	}, nil)
	if err != nil {
		return machine{}, err
	}
	if match.dir == "" {
		return machine{}, fmt.Errorf("no local node with UUID %s", target)
	}
	return match, nil
}
