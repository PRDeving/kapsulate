package main

import (
	collector "go.opentelemetry.io/proto/otlp/collector/metrics/v1"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/metrics"
)

func decodeMetrics(request *collector.ExportMetricsServiceRequest, limits hostspec.Resources) (usage, bool) {
	s, ok := metrics.Decode(request, limits)
	return usage{metrics: s.Request, CPUPercent: s.CPUPercent, RAMMiB: s.RAMMiB, StorageMiB: s.StorageMiB,
		UptimeSeconds: s.UptimeSeconds, RuntimeActive: s.RuntimeActive}, ok
}
