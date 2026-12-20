package main

import (
	"time"

	collector "go.opentelemetry.io/proto/otlp/collector/metrics/v1"
)

const sampleTTL = 15 * time.Second

// Missing fields are distinct from a legitimate zero measurement.
type usage struct {
	metrics       *collector.ExportMetricsServiceRequest
	Services      *serviceInventory `json:"services,omitempty"`
	RAMMiB        *int              `json:"ram_mib"`
	StorageMiB    *int              `json:"storage_mib"`
	CPUPercent    *float64          `json:"cpu_percent,omitempty"`
	UptimeSeconds *int64            `json:"uptime_seconds,omitempty"`
	RuntimeActive *bool             `json:"runtime_active,omitempty"`
	AgeSeconds    *int64            `json:"age_seconds,omitempty"`
}

func (t *nodeChannels) read(id, state string, now time.Time) usage {
	if state == "stopped" || state == "sleeping" {
		return usage{RAMMiB: new(int)}
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	s := t.streams[id]
	if state != "running" || s == nil || s.received.IsZero() {
		return usage{}
	}
	// Freshness always uses the host's monotonic clock, never guest time.
	elapsed := max(now.Sub(s.received), 0)
	age := int64(elapsed / time.Second)
	if elapsed >= sampleTTL {
		return usage{AgeSeconds: &age}
	}
	result := s.last
	result.AgeSeconds = &age
	return result
}

func (t *nodeChannels) healthy(id string) bool {
	sample := t.read(id, "running", time.Now())
	return sample.RuntimeActive != nil && *sample.RuntimeActive && t.connected(id)
}
