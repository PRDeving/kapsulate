package main

import (
	"encoding/json"
	"fmt"
	"io"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"text/tabwriter"

	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

type serviceInventory struct {
	Entries   []tcpService `json:"entries"`
	Truncated bool         `json:"truncated,omitempty"`
}

type tcpService struct {
	StreamID string `json:"stream_id,omitempty"`

	Port          int    `json:"port"`
	Name          string `json:"name"`
	Source        string `json:"source"`
	ContainerPort int    `json:"container_port,omitempty"`
	Project       string `json:"project,omitempty"`
	Health        string `json:"health,omitempty"`
	Loopback      bool   `json:"loopback"`
	Forwarded     []int  `json:"forwarded,omitempty"`
}

var serviceName = regexp.MustCompile(`^[a-zA-Z0-9_.-]{1,63}$`)

// Never let bad discovery data suppress valid gauges or retain a previous inventory.
func decodeServices(raw *rpc.ServiceInventory) *serviceInventory {
	if raw == nil || len(raw.Entries) > 128 {
		return nil
	}
	result := &serviceInventory{Entries: make([]tcpService, 0, len(raw.Entries)), Truncated: raw.Truncated}
	seen := map[uint32]bool{}
	for _, item := range raw.Entries {
		if item == nil || item.Port == 0 || item.Port == 22 || item.Port > 65535 || seen[item.Port] || !serviceName.MatchString(item.Name) {
			return nil
		}
		seen[item.Port] = true
		switch item.Source {
		case "docker":
			if item.ContainerPort == 0 || item.ContainerPort > 65535 || item.Project != "" && !serviceName.MatchString(item.Project) {
				return nil
			}
			switch item.Health {
			case "", "healthy", "unhealthy", "starting":
			default:
				return nil
			}
		case "native":
			if item.ContainerPort != 0 || item.Project != "" || item.Health != "" {
				return nil
			}
		default:
			return nil
		}
		result.Entries = append(result.Entries, tcpService{Port: int(item.Port), Name: item.Name, Source: item.Source, ContainerPort: int(item.ContainerPort), Project: item.Project, Health: item.Health, Loopback: item.Loopback})
	}
	sort.Slice(result.Entries, func(i, j int) bool { return result.Entries[i].Port < result.Entries[j].Port })
	return result
}

// The guest cannot assert host forwards. Join them at read time without mutating the cache.
func (inv *serviceInventory) withTunnels(rows []portInfo) *serviceInventory {
	out := *inv
	out.Entries = make([]tcpService, len(inv.Entries))
	copy(out.Entries, inv.Entries)
	for i, service := range out.Entries {
		for _, row := range rows {
			if row.Status == "active" && row.Remote == service.Port && service.Loopback {
				out.Entries[i].Forwarded = append(out.Entries[i].Forwarded, row.Local)
			}
		}
	}
	return &out
}

func (inv *serviceInventory) print(out io.Writer, asJSON bool) error {
	if asJSON {
		return json.NewEncoder(out).Encode(inv)
	}
	if inv == nil {
		_, err := fmt.Fprintln(out, "No recent service inventory.")
		return err
	}
	if len(inv.Entries) == 0 {
		_, err := fmt.Fprintln(out, "No listening TCP services.")
		return err
	}
	w := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(w, "SERVICE\tPORT\tSOURCE\tINTERNAL\tSTATUS\tLOCAL TUNNEL")
	for _, service := range inv.Entries {
		name, inner, health, local := service.Name, "-", "listening", "-"
		if service.Project != "" {
			name = service.Project + "/" + name
		}
		if service.ContainerPort != 0 {
			inner = strconv.Itoa(service.ContainerPort)
			health = "published"
		}
		if service.Health != "" {
			health = service.Health
		}
		if !service.Loopback {
			local = "unreachable via 127.0.0.1"
		}
		if len(service.Forwarded) > 0 {
			var addrs []string
			for _, port := range service.Forwarded {
				addrs = append(addrs, fmt.Sprintf("127.0.0.1:%d", port))
			}
			local = strings.Join(addrs, ", ")
		}
		fmt.Fprintf(w, "%s\t%d\t%s\t%s\t%s\t%s\n", name, service.Port, service.Source, inner, health, local)
	}
	if inv.Truncated {
		fmt.Fprintln(w, "Partial inventory (128 ports).")
	}
	return w.Flush()
}
