package main

import "sync/atomic"

// A fresh local stream ID belongs to one delegated tunnel and one host
// registration. It is never included in the CLI inventory or sent to the VM.
type publication struct {
	owner, key string

	waking atomic.Bool
}

// A sleeping node has no live telemetry. Advertise only ports still
// reserved by this daemon, without inventing health or resource samples.
func (h *host) savedServices(id string) *serviceInventory {
	inv := &serviceInventory{}
	byPort := map[int]int{}
	for _, t := range h.forwards.list(id) {
		i, ok := byPort[t.Remote]
		if !ok {
			i = len(inv.Entries)
			byPort[t.Remote] = i
			inv.Entries = append(inv.Entries, tcpService{Port: t.Remote, Name: "tcp", Source: "native", Loopback: true})
		}
		svc := &inv.Entries[i]
		if t.proxy != nil {
			svc.Name, svc.Source, svc.ContainerPort = t.Service, t.Source, t.ContainerPort
		}
		svc.Forwarded = append(svc.Forwarded, t.Local)
	}
	if len(inv.Entries) == 0 {
		return nil
	}
	return inv
}

func (h *host) offers(owner string, nodes []nodeStatus) map[string]*tunnel {
	offers := make(map[string]*tunnel)
	for _, n := range nodes {
		inv := n.SleepingServices
		if n.Usage != nil && n.Usage.RuntimeActive != nil && *n.Usage.RuntimeActive {
			inv = n.Usage.Services
		}
		if inv == nil || n.WakeDisabled {
			continue
		}
		for i := range inv.Entries {
			svc := &inv.Entries[i]
			for _, port := range svc.Forwarded {
				t := h.forwards.find(n.ID, port)
				if t != nil && t.Remote == svc.Port && t.proxy != nil && t.proxy.owner == owner && t.matches(inv) {
					offers[t.proxy.key] = t
					svc.StreamID = t.proxy.key

					break
				}
			}
		}
	}
	return offers
}
