package main

import (
	"math"

	"testing"
	"time"

	collector "go.opentelemetry.io/proto/otlp/collector/metrics/v1"
	common "go.opentelemetry.io/proto/otlp/common/v1"
	metrics "go.opentelemetry.io/proto/otlp/metrics/v1"
	resource "go.opentelemetry.io/proto/otlp/resource/v1"
	"google.golang.org/protobuf/proto"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

func snapshotRequest() *collector.ExportMetricsServiceRequest {
	scope := &metrics.ScopeMetrics{Scope: &common.InstrumentationScope{Name: "kapsulate.runtime"}}
	gauge := func(name, unit string, value int64) {
		point := &metrics.NumberDataPoint{TimeUnixNano: 1, Value: &metrics.NumberDataPoint_AsInt{AsInt: value}}
		scope.Metrics = append(scope.Metrics, &metrics.Metric{Name: name, Unit: unit, Data: &metrics.Metric_Gauge{Gauge: &metrics.Gauge{DataPoints: []*metrics.NumberDataPoint{point}}}})
	}
	gauge("kapsulate.node.cpu.utilization", "1", 0)
	scope.Metrics[0].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsDouble{AsDouble: 0.125}
	gauge("kapsulate.node.memory.usage", "By", 40<<20)
	gauge("kapsulate.node.disk.usage", "By", (80<<20)-1)
	gauge("kapsulate.node.uptime", "s", 500)
	gauge("kapsulate.runtime.active", "1", 0)
	return &collector.ExportMetricsServiceRequest{ResourceMetrics: []*metrics.ResourceMetrics{{ScopeMetrics: []*metrics.ScopeMetrics{scope}}}}
}

func TestValidateMetrics(t *testing.T) {
	for name, invalid := range map[string]func([]*metrics.Metric){
		"NaN": func(ms []*metrics.Metric) {
			ms[0].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsDouble{AsDouble: math.NaN()}
		},
		"out of range": func(ms []*metrics.Metric) {
			ms[0].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsDouble{AsDouble: 1.02}
		},
		"ram": func(ms []*metrics.Metric) {
			ms[1].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsInt{AsInt: 4097 << 20}
		},
		"disk": func(ms []*metrics.Metric) {
			ms[2].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsInt{AsInt: 32769 << 20}
		},
		"unit":      func(ms []*metrics.Metric) { ms[1].Unit = "MiBy" },
		"unknown":   func(ms []*metrics.Metric) { ms[3].Name = "unknown" },
		"missing":   func(ms []*metrics.Metric) { ms[2].Data = nil },
		"duplicate": func(ms []*metrics.Metric) { ms[2] = ms[1] },
		"active": func(ms []*metrics.Metric) {
			ms[4].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsInt{AsInt: 2}
		},
		"negative": func(ms []*metrics.Metric) {
			ms[3].GetGauge().DataPoints[0].Value = &metrics.NumberDataPoint_AsInt{AsInt: -1}
		},
	} {
		req := snapshotRequest()
		invalid(req.ResourceMetrics[0].ScopeMetrics[0].Metrics)
		if _, ok := decodeMetrics(req, hostspec.DefaultResources()); ok {
			t.Errorf("accepted %s", name)
		}
	}
}

func TestTelemetryLifecycle(t *testing.T) {
	var cache nodeChannels
	first, other := hostspec.NewUUID(), hostspec.NewUUID()
	client := &nodeStream{commands: newMailbox(t.TempDir()+"/events.db", first)}
	cache.streams = map[string]*nodeStream{first: client}
	request := snapshotRequest()
	request.ResourceMetrics[0].Resource = &resource.Resource{Attributes: []*common.KeyValue{{Key: "node.id", Value: &common.AnyValue{Value: &common.AnyValue_StringValue{StringValue: other}}}}}
	backend := cache.backend(client, hostspec.DefaultResources())
	must(t, backend.Metrics(&rpc.Sample{Metrics: request}))
	if err := backend.Metrics(&rpc.Sample{Metrics: &collector.ExportMetricsServiceRequest{}}); err == nil {
		t.Fatal("empty metrics accepted")
	}
	now := time.Now()
	u := cache.read(first, "running", now)
	if u.CPUPercent == nil || *u.CPUPercent != 12.5 || u.RuntimeActive == nil || *u.RuntimeActive || *u.RAMMiB != 40 || *u.StorageMiB != 80 || *u.UptimeSeconds != 500 {
		t.Fatal(u)
	}
	if stale := cache.read(first, "running", now.Add(sampleTTL)); stale.AgeSeconds == nil || stale.RAMMiB != nil || stale.CPUPercent != nil || stale.RuntimeActive != nil {
		t.Fatal("expired measurement was still displayed", stale)
	}
	if cache.read(other, "running", now) != (usage{}) || cache.read(first, "paused", now) != (usage{}) {
		t.Fatal("measurement leaked across nodes or VM states")
	}
	client.cancel = func() {}
	client.done = make(chan struct{})
	close(client.done)
	cache.forget(first)
	if cache.read(first, "running", now) != (usage{}) {
		t.Fatal("measurement survived removal")
	}
}

func TestHostReportKeepsOTLPGaugesWithoutGuestMetadata(t *testing.T) {
	request := snapshotRequest()
	resourceMetrics := request.ResourceMetrics[0]
	resourceMetrics.Resource = &resource.Resource{Attributes: []*common.KeyValue{{Key: "private"}}}
	metric := resourceMetrics.ScopeMetrics[0].Metrics[2]
	metric.Description = "private"
	metric.GetGauge().DataPoints[0].Attributes = []*common.KeyValue{{Key: "private"}}
	u, ok := decodeMetrics(request, hostspec.DefaultResources())
	if !ok {
		t.Fatal("valid metrics rejected")
	}
	u.AgeSeconds = new(int64)
	u.Services = &serviceInventory{Entries: []tcpService{{Port: 8080, Project: "private"}}}
	if !proto.Equal(u.metrics, snapshotRequest()) {
		t.Fatal("OTLP precision, timestamp or privacy changed")
	}
}
