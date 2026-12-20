package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"text/tabwriter"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

// Keep the local view separate from the deliberately smaller BYOD report.
type nodeInfo struct {
	Power       powerState         `json:"power"`
	UUID        string             `json:"uuid"`
	Name        string             `json:"name"`
	Project     string             `json:"project"`
	Provider    string             `json:"provider"`
	Mode        string             `json:"mode"`
	Source      string             `json:"source,omitempty"`
	State       string             `json:"state"`
	Connected   bool               `json:"connected"`
	Internet    bool               `json:"internet"`
	Provisioned bool               `json:"provisioned"`
	Resources   hostspec.Resources `json:"resources"`
	Usage       usage              `json:"usage"`
	Error       string             `json:"error,omitempty"`
	source      provider.ChannelSource
}

func (h *host) info(m machine) nodeInfo {
	info := nodeInfo{UUID: m.UUID, Name: m.Name, Project: m.Project, Provider: m.Provider, Mode: m.Mode, Source: m.Source, Internet: m.Internet,
		Provisioned: files.Regular(m.path("provisioned")), Resources: m.Resources}
	instance, err := h.instance(m)
	if err == nil {
		info.State, err = instance.Status()
		info.source, _ = instance.(provider.ChannelSource)
	}
	if err != nil {
		info.State = "unavailable"
		info.Error = err.Error()
	}
	info.Power, err = m.powerState()
	if err != nil {
		info.Error = err.Error()
	} else if info.State == "stopped" && info.Power.Sleeping {
		info.State = "sleeping"
	}
	info.Connected = info.State == "running" && h.channels.connected(m.UUID)
	info.Usage = h.channels.read(m.UUID, info.State, time.Now())
	if info.Usage.Services != nil {
		if s := h.channels.lookup(m.UUID); s != nil {
			info.Usage.Services = info.Usage.Services.withTunnels(h.portList(m.UUID))
		} else {
			info.Usage.Services = nil
		}
	}
	return info
}

func (h *host) inventory(warnings *os.File) ([]nodeInfo, error) {
	nodes := []nodeInfo{}
	err := h.records(func(name string, r record) error {
		m, err := h.registered(r.Source, r.UUID)
		if err == nil && m.Project != name {
			err = fmt.Errorf("inconsistent node identity")
		}
		if err == nil {
			err = m.load(r.UUID)
		}
		if err != nil {
			fmt.Fprintf(warnings, "Skipped record %s: %v\n", name, err)
			return nil
		}
		nodes = append(nodes, h.info(m))
		return nil
	}, warnings)
	return nodes, err
}

func internetMode(enabled bool) string {
	if enabled {
		return "on"
	}
	return "off"
}

func cpuCell(n nodeInfo) string {
	if n.State == "stopped" || n.State == "sleeping" {
		return fmt.Sprintf("0%%/%d", n.Resources.CPU)
	}
	if n.Usage.CPUPercent == nil {
		return fmt.Sprintf("-/%d", n.Resources.CPU)
	}
	return fmt.Sprintf("%.1f%%/%d", *n.Usage.CPUPercent, n.Resources.CPU)
}

func usageCell(used *int, total int) string {
	value := "-"
	if used != nil {
		value = strconv.Itoa(*used)
	}
	return value + "/" + strconv.Itoa(total)
}

func (h *host) list(op local.Operation, s streams) error {
	nodes, err := h.inventory(s.err)
	if err != nil {
		return err
	}
	if op.JSON {
		return json.NewEncoder(s.out).Encode(nodes)
	}
	if len(nodes) == 0 {
		_, err = fmt.Fprintln(s.out, "No registered nodes.")
		return err
	}
	table := tabwriter.NewWriter(s.out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(table, "UUID\tNAME\tSTATE\tPROVIDER\tCPU (%/vCPU)\tRAM (MiB)\tDISK (MiB)\tINTERNET\tMODE\tPATH")
	for _, n := range nodes {
		fmt.Fprintf(table, "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", n.UUID, n.Name, n.State, n.Provider, cpuCell(n),
			usageCell(n.Usage.RAMMiB, n.Resources.RAMMiB), usageCell(n.Usage.StorageMiB, n.Resources.StorageMiB), internetMode(n.Internet), n.Mode, n.Source)
		if n.Error != "" {
			fmt.Fprintf(s.err, "%s: %s\n", n.UUID, n.Error)
		}
	}
	return table.Flush()
}

func (h *host) inspect(ctx context.Context, op local.Operation, s streams) error {
	if op.Action == "list" {
		return h.list(op, s)
	}
	m, err := h.resolve(op.Target)
	if err != nil {
		return err
	}
	if err = m.load(m.UUID); err != nil {
		return err
	}
	if op.Action == "logs" {
		instance, err := h.instance(m)
		if err != nil {
			return err
		}
		return instance.Logs(ctx, op.Tail, op.Follow, s.out)
	}
	n := h.info(m)
	if op.Action == "services" {
		return n.Usage.Services.print(s.out, op.JSON)
	}
	if op.JSON {
		return json.NewEncoder(s.out).Encode(n)
	}
	fmt.Fprintf(s.out, "UUID: %s\nName: %s\nProject: %s\nState: %s\nProvider: %s\nMode: %s\n", n.UUID, n.Name, n.Project, n.State, n.Provider, n.Mode)
	fmt.Fprintln(s.out, "Internet:", internetMode(n.Internet))
	fmt.Fprintf(s.out, "Power: %s · idle timeout %s\n", n.Power.Policy, n.Power.IdleTimeout)
	if n.State == "sleeping" && n.Power.WakeAt != 0 {
		fmt.Fprintln(s.out, "Next wake-up:", time.UnixMilli(n.Power.WakeAt).Format(time.RFC3339))
	}
	if n.Connected {
		fmt.Fprintln(s.out, "gRPC channel: connected")
	} else {
		fmt.Fprintln(s.out, "gRPC channel: disconnected")
	}
	if n.Source != "" {
		fmt.Fprintln(s.out, "Path:", n.Source)
	}
	if !n.Provisioned {
		fmt.Fprintln(s.out, "Provisioning pending")
	}
	if n.Error != "" {
		fmt.Fprintln(s.out, "Error:", n.Error)
	}
	u := n.Usage
	runtimeStatus := "no data"
	if u.RuntimeActive != nil {
		runtimeStatus = "inactive"
		if *u.RuntimeActive {
			runtimeStatus = "running"
		}
	} else if u.AgeSeconds != nil {
		runtimeStatus = "no recent data"
	}
	fmt.Fprintln(s.out, "Runtime:", runtimeStatus)
	fmt.Fprintf(s.out, "CPU (%%/vCPU): %s\nRAM: %s MiB\nDisk: %s MiB\n", cpuCell(n), usageCell(u.RAMMiB, n.Resources.RAMMiB), usageCell(u.StorageMiB, n.Resources.StorageMiB))
	if u.UptimeSeconds != nil {
		seconds := *u.UptimeSeconds
		fmt.Fprintf(s.out, "Uptime: %dh %02dm %02ds\n", seconds/3600, seconds/60%60, seconds%60)
	}
	if u.AgeSeconds != nil {
		fmt.Fprintf(s.out, "Last sample: %d s ago\n", *u.AgeSeconds)
	}
	return nil
}

func printResources(out *os.File, r hostspec.Resources) error {
	_, err := fmt.Fprintf(out, "CPU: %d vCPU\nRAM: %d MiB\nDisk: %d MiB\n", r.CPU, r.RAMMiB, r.StorageMiB)
	return err
}

// Read only published, atomic registrations. Inspection must also work during
// boot, while the lifecycle lock is held for provisioning.
func (h *host) records(visit func(string, record) error, warnings *os.File) error {
	entries, err := os.ReadDir(h.root)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if !entry.IsDir() || !projectPattern.MatchString(entry.Name()) {
			continue
		}
		folder := filepath.Join(h.root, entry.Name(), "host")
		if !files.Directory(folder) {
			continue
		}
		var r record
		if err := files.ReadJSON(filepath.Join(folder, "launcher.json"), &r); err != nil {
			if os.IsNotExist(err) {
				continue
			}
			if warnings == nil {
				return err
			}
			fmt.Fprintf(warnings, "Skipped record %s: %v\n", entry.Name(), err)
			continue
		}
		if err := visit(entry.Name(), r); err != nil {
			return err
		}
	}
	return nil
}
