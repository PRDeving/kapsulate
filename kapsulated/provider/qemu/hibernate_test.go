package qemu

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"strings"
	"testing"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func TestHibernateOnlyPrivateDisks(t *testing.T) {
	for _, mode := range []string{"empty", "fs"} {
		instance := Provider{}.Open(provider.Node{Record: provider.Record{Mode: mode}})
		_, canSave := instance.(provider.Hibernator)
		_, prepare := instance.(provider.HibernatePreparer)
		_, channel := instance.(provider.ChannelSource)
		if canSave != (mode == "empty") || prepare != canSave || !channel {
			t.Fatal(mode)
		}
	}
}

func snapshotFixture(t *testing.T) machine {
	return machine{Node: provider.Node{Dir: t.TempDir(), Record: provider.Record{Mode: "empty", UUID: hostspec.NewUUID(), Resources: hostspec.DefaultResources()}}}
}

func replies(data string, sent *bytes.Buffer) *monitorClient {
	return &monitorClient{enc: json.NewEncoder(sent), dec: json.NewDecoder(strings.NewReader(data))}
}

func TestSnapshotSaveAndResume(t *testing.T) {
	m := snapshotFixture(t)
	var sent bytes.Buffer
	must(t, m.saveSession(replies(`{"return":{}}{"event":"STOP"}{"return":""}`, &sent)))
	if !strings.Contains(sent.String(), `"execute":"stop"`) || !strings.Contains(sent.String(), "savevm kapsulate-idle") || strings.Contains(sent.String(), "cont") {
		t.Fatal(sent.String())
	}
	saved, err := m.saved()
	must(t, err)
	if !saved {
		t.Fatal("missing session")
	}
	reopened := Provider{}.Open(m.Node)
	next := m.Resources
	next.CPU++
	if reopened.Resize(context.Background(), next, io.Discard) == nil {
		t.Fatal("resized a hibernated VM")
	}
	for _, result := range []string{`{"return":"snapshot missing"}`, `{"return":""}{"error":{"desc":"link failed"}}`, `{"return":""}{"return":{}}{"error":{"desc":"cont failed"}}`} {
		sent.Reset()
		if m.restoreSession(replies(result, &sent)) == nil || strings.Contains(sent.String(), "delvm") || !files.Regular(m.path(sleepFile)) {
			t.Fatal(sent.String())
		}
	}
	sent.Reset()
	must(t, m.restoreSession(replies(`{"return":""}{"return":{}}{"event":"RESUME"}{"return":{}}{"return":""}`, &sent)))
	lines := strings.Split(strings.TrimSpace(sent.String()), "\n")
	if len(lines) != 4 || !strings.Contains(lines[0], "loadvm "+sleepTag) || !strings.Contains(lines[1], `"up":false`) || !strings.Contains(lines[2], `"cont"`) || !strings.Contains(lines[3], "delvm "+sleepTag) {
		t.Fatal(lines)
	}
	if saved, err := m.saved(); err != nil || saved {
		t.Fatal(saved, err)
	}
}

func TestSnapshotFailureContinuesGuest(t *testing.T) {
	m := snapshotFixture(t)
	var sent bytes.Buffer
	err := m.saveSession(replies(`{"return":{}}{"return":"No space left on device"}{"return":{}}`, &sent))
	if err == nil || !strings.Contains(err.Error(), "No space") || !strings.Contains(sent.String(), `"cont"`) || files.Regular(m.path(sleepFile)) {
		t.Fatal(err, sent.String())
	}
}

func TestInvalidSessionCannotBecomeColdBoot(t *testing.T) {
	m := snapshotFixture(t)
	must(t, os.WriteFile(m.path(sleepFile), []byte("truncated"), 0600))
	if _, err := m.saved(); err == nil {
		t.Fatal("accepted invalid marker")
	}
	must(t, files.WriteJSON(m.path(sleepFile), savedSession{m.UUID, m.Resources}))
	m.Resources.RAMMiB *= 2
	if _, err := m.saved(); err == nil {
		t.Fatal("accepted incompatible RAM")
	}
}

func TestUnknownResumeOutcomePreventsReplay(t *testing.T) {
	m := snapshotFixture(t)
	must(t, files.WriteJSON(m.path(sleepFile), savedSession{m.UUID, m.Resources}))
	var sent bytes.Buffer
	// A disconnected monitor after cont is not proof that the guest never ran.
	if err := m.restoreSession(replies(`{"return":""}{"return":{}}`, &sent)); err == nil {
		t.Fatal("silently accepted a lost acknowledgement")
	}
	if _, err := m.saved(); err == nil || !files.Regular(m.path(restoringFile)) {
		t.Fatal("ambiguous restore would permit another boot")
	}
}
