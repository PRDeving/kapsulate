package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"
	"time"

	bolt "go.etcd.io/bbolt"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

func batch(indices ...int64) *rpc.Batch {
	b := new(rpc.Batch)
	for _, seq := range indices {
		b.Events = append(b.Events, &rpc.Event{Seq: seq, Source: "beads", Kind: "task.created", TsMs: 1, Data: []*rpc.Attribute{{Name: "task", Value: "t"}}})
	}
	return b
}
func TestEventCommitAndLostReply(t *testing.T) {
	id, path := hostspec.NewUUID(), filepath.Join(t.TempDir(), "events.db")
	send := func(b *rpc.Batch, code codes.Code, want int64) {
		t.Helper()
		ack, err := newMailbox(path, id).publish(b)
		if status.Code(err) != code || ack != want {
			t.Fatalf("ack=%d, error=%v", ack, err)
		}
	}
	send(batch(2), codes.FailedPrecondition, 0)
	send(batch(1, 2), codes.OK, 2)
	send(batch(1, 2), codes.OK, 2)
	conflict := batch(2, 3)
	conflict.Events[0].Kind = "task.deleted"
	send(conflict, codes.FailedPrecondition, 0)
	send(batch(4), codes.FailedPrecondition, 0)
	send(batch(1, 2, 3), codes.OK, 3)
	send(batch(1), codes.OK, 1)
	send(batch(4, 6), codes.InvalidArgument, 0)
	send(batch(), codes.InvalidArgument, 0)
	duplicate := batch(4)
	duplicate.Events[0].Data = append(duplicate.Events[0].Data, duplicate.Events[0].Data[0])
	send(duplicate, codes.InvalidArgument, 0)
	db, err := bolt.Open(path, 0600, &bolt.Options{ReadOnly: true, Timeout: time.Second})
	must(t, err)
	defer db.Close()
	must(t, db.View(func(tx *bolt.Tx) error {
		b := tx.Bucket([]byte(id))
		if b.Sequence() != 3 || b.Stats().KeyN != 3 {
			t.Fatal("wrong number of events")
		}
		var payload map[string]any
		must(t, json.Unmarshal(b.Get(binary.BigEndian.AppendUint64(nil, 1)), &payload))
		for _, field := range []string{"seq", "id", "ref"} {
			if _, found := payload[field]; found {
				t.Fatalf("unexpected %s in stored event: %v", field, payload)
			}
		}
		return nil
	}))
}
func TestNoAcknowledgementWithoutStorage(t *testing.T) {
	ack, err := newMailbox(t.TempDir()+"/missing/events.db", hostspec.NewUUID()).publish(batch(1))
	if ack != 0 || status.Code(err) != codes.Unavailable {
		t.Fatal(ack, err)
	}
}

func TestDurableCommandAndTransactionalResult(t *testing.T) {
	path, node := filepath.Join(t.TempDir(), "events.db"), hostspec.NewUUID()
	q := newMailbox(path, node)
	const message = "  @hook:any $(date)\n\t' 🚀\n"
	id, waiter, err := q.enqueue(message)
	must(t, err)
	stop := errors.New("connection lost")
	for i := 0; i < 2; i++ {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		err := newMailbox(path, node).subscribe(ctx, func(cmd *rpc.Command) error {
			if cmd.Id != id || cmd.GetSend() != message {
				t.Fatal("changed command")
			}
			return stop
		})
		cancel()
		if err != stop {
			t.Fatal(err)
		}
	}
	events := batch(1, 2, 3)
	for i, phase := range []string{"accepted", "started", "completed"} {
		e := events.Events[i]
		e.Kind = "command." + phase
		e.Source = "runtime"
		e.Ref = id
	}
	bad := proto.Clone(events).(*rpc.Batch)
	bad.Events[2].Kind = "command.started"
	if _, err := q.publish(bad); status.Code(err) != codes.FailedPrecondition {
		t.Fatal("out of order result", err)
	}
	select {
	case <-waiter:
		t.Fatal("notified before commit")
	default:
	}
	for i := 0; i < 2; i++ {
		if ack, err := q.publish(events); err != nil || ack != 3 {
			t.Fatal(ack, err)
		}
	}
	if len(waiter) != 1 || (<-waiter).Kind != "command.completed" {
		t.Fatal("missing terminal event")
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	err = newMailbox(path, node).subscribe(ctx, func(*rpc.Command) error { t.Fatal("redelivered accepted command"); return nil })
	if !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}

func TestSubscriptionKeepsEnqueueOrderAcrossWindowsAndReconnects(t *testing.T) {
	q := newMailbox(filepath.Join(t.TempDir(), "events.db"), hostspec.NewUUID())
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	var ids []string
	for i := 0; i < 35; i++ {
		id, _, err := q.enqueue("one")
		must(t, err)
		ids = append(ids, id)
	}
	event := batch(1)
	event.Events[0].Source = "runtime"
	event.Events[0].Kind = "command.rejected"
	event.Events[0].Ref = ids[1]
	_, err := q.publish(event)
	must(t, err)
	ids = append(ids[:1], ids[2:]...)
	q = newMailbox(q.path, q.id)
	seen := 0
	done := errors.New("done")
	err = q.subscribe(ctx, func(cmd *rpc.Command) error {
		if cmd.Id != ids[seen] {
			t.Fatal("command delivery out of order")
		}
		seen++
		if seen == len(ids) {
			if cmd.GetSend() == "two" {
				return done
			}
			id, _, err := q.enqueue("two")
			must(t, err)
			ids = append(ids, id)
		}
		return nil
	})
	if err != done || seen != 35 {
		t.Fatal(seen, err)
	}
}

func TestRemoteSendSurvivesRedeliveryAndRestart(t *testing.T) {
	path, node, request := filepath.Join(t.TempDir(), "events.db"), hostspec.NewUUID(), hostspec.NewUUID()
	const message = "Review the tests\n  preserve whitespace "
	for range 2 {
		must(t, newMailbox(path, node).sendRemote(request, message))
	}
	must(t, readDatabase(path, func(tx *bolt.Tx) error {
		pending := tx.Bucket(pendingCommands)
		if pending.Stats().KeyN != 1 {
			t.Fatal("duplicate send")
		}
		_, data := pending.Cursor().First()
		var cmd rpc.Command
		must(t, proto.Unmarshal(data, &cmd))
		if cmd.Id != request || cmd.GetSend() != message {
			t.Fatal("changed remote command")
		}
		return nil
	}))
	q := newMailbox(path, node)
	events := batch(1, 2, 3)
	for i, phase := range []string{"accepted", "started", "completed"} {
		e := events.Events[i]
		e.Kind, e.Source, e.Ref = "command."+phase, "runtime", request
	}
	_, err := q.publish(events)
	must(t, err)
	must(t, newMailbox(path, node).sendRemote(request, message))
	if err := q.sendRemote(request, "other"); !errors.Is(err, eventConflict) {
		t.Fatal(err)
	}
	must(t, readDatabase(path, func(tx *bolt.Tx) error {
		if k, _ := tx.Bucket(pendingCommands).Cursor().First(); k != nil {
			t.Fatal("requeued a completed command")
		}
		return nil
	}))
}
