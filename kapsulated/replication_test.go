package main

import (
	"encoding/json"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"path/filepath"
	"reflect"
	"testing"
)

func TestHostRetainsNotificationsAfterManagerAck(t *testing.T) {
	n := nodeStatus{ID: hostspec.NewUUID(), journal: filepath.Join(t.TempDir(), "events.db")}
	b := batch(1, 2, 3)
	b.Events[0].PatchJson = []byte(`{"id":"t","title":"Review"}`)
	notice := b.Events[1]
	notice.Source, notice.Kind, notice.Data = "runtime", "notification.created", nil
	notice.PatchJson = []byte(`{"kind":"notify","task":"t","message":"Review ready"}`)
	b.Events[2].Kind = "task.deleted"
	b.Events[2].PatchJson = []byte(`{}`)
	for range 2 { // Reopen the host journal and retry the same VM publication.
		if ack, err := newMailbox(n.journal, n.ID).publish(b); err != nil || ack != 3 {
			t.Fatal(ack, err)
		}
	}

	first, err := journalBatch(n, 0)
	must(t, err)
	replay, err := journalBatch(n, 0)
	must(t, err)
	if len(first) != 3 || !reflect.DeepEqual(first, replay) {
		t.Fatal("journal changed after read")
	}
	tail, err := journalBatch(n, 2)
	must(t, err)
	if !reflect.DeepEqual(first[2:], tail) {
		t.Fatal("cursor ignored")
	}
	var stored nodeEvent
	must(t, json.Unmarshal(replay[1].Event, &stored))
	if stored.Source != notice.Source || stored.Kind != notice.Kind || stored.Timestamp != notice.TsMs ||
		string(stored.Patch) != string(notice.PatchJson) {
		t.Fatal("notification lost or modified", stored)
	}
}
