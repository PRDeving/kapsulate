// Package metrics validates and projects the five runtime gauges at both trust boundaries.
package metrics

import (
	"math"

	collector "go.opentelemetry.io/proto/otlp/collector/metrics/v1"
	common "go.opentelemetry.io/proto/otlp/common/v1"
	metrics "go.opentelemetry.io/proto/otlp/metrics/v1"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

type Sample struct {
	Request       *collector.ExportMetricsServiceRequest `json:"-"`
	CPUPercent    *float64                               `json:"cpu_percent,omitempty"`
	RAMMiB        *int                                   `json:"ram_mib,omitempty"`
	StorageMiB    *int                                   `json:"storage_mib,omitempty"`
	UptimeSeconds *int64                                 `json:"uptime_seconds,omitempty"`
	RuntimeActive *bool                                  `json:"runtime_active,omitempty"`
}

func Decode(request *collector.ExportMetricsServiceRequest, limits hostspec.Resources) (Sample, bool) {
	resources := request.GetResourceMetrics()
	if len(resources) != 1 || len(resources[0].GetScopeMetrics()) != 1 {
		return Sample{}, false
	}
	scope := resources[0].GetScopeMetrics()[0]
	if scope.GetScope().GetName() != "kapsulate.runtime" || len(scope.GetMetrics()) != 5 {
		return Sample{}, false
	}
	// Forward only the validated gauge fields, never guest-provided resource
	// attributes, descriptions, labels, exemplars or unknown protobuf fields.
	safe := &metrics.ScopeMetrics{Scope: &common.InstrumentationScope{Name: "kapsulate.runtime"}}
	result := Sample{Request: &collector.ExportMetricsServiceRequest{ResourceMetrics: []*metrics.ResourceMetrics{{ScopeMetrics: []*metrics.ScopeMetrics{safe}}}}}
	for _, metric := range scope.GetMetrics() {
		points := metric.GetGauge().GetDataPoints()
		if len(points) != 1 || points[0].GetTimeUnixNano() == 0 || points[0].GetFlags() != 0 {
			return Sample{}, false
		}
		p := points[0]
		safe.Metrics = append(safe.Metrics, &metrics.Metric{Name: metric.Name, Unit: metric.Unit,
			Data: &metrics.Metric_Gauge{Gauge: &metrics.Gauge{DataPoints: []*metrics.NumberDataPoint{
				{TimeUnixNano: p.TimeUnixNano, Value: p.Value},
			}}}})
		if metric.Name == "kapsulate.node.cpu.utilization" {
			v, ok := p.Value.(*metrics.NumberDataPoint_AsDouble)
			if !ok || metric.Unit != "1" || math.IsNaN(v.AsDouble) || v.AsDouble < 0 || v.AsDouble > 1 {
				return Sample{}, false
			}
			percent := v.AsDouble * 100
			result.CPUPercent = &percent
			continue
		}
		value, ok := p.Value.(*metrics.NumberDataPoint_AsInt)
		if !ok || value.AsInt < 0 {
			return Sample{}, false
		}
		n := value.AsInt
		switch metric.Name {
		case "kapsulate.node.memory.usage":
			if metric.Unit != "By" || n > int64(limits.RAMMiB)<<20 {
				return Sample{}, false
			}
			mib := int(n >> 20)
			result.RAMMiB = &mib
		case "kapsulate.node.disk.usage":
			if metric.Unit != "By" || n > int64(limits.StorageMiB)<<20 {
				return Sample{}, false
			}
			mib := int((uint64(n) + (1 << 20) - 1) >> 20)
			result.StorageMiB = &mib
		case "kapsulate.node.uptime":
			if metric.Unit != "s" {
				return Sample{}, false
			}
			result.UptimeSeconds = &n
		case "kapsulate.runtime.active":
			if metric.Unit != "1" || n > 1 {
				return Sample{}, false
			}
			active := n == 1
			result.RuntimeActive = &active
		default:
			return Sample{}, false
		}
	}
	return result, result.CPUPercent != nil && result.RAMMiB != nil && result.StorageMiB != nil && result.UptimeSeconds != nil && result.RuntimeActive != nil
}
