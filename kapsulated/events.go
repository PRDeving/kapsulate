package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"syscall"
	"time"

	bolt "go.etcd.io/bbolt"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodeevent"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

var eventName = regexp.MustCompile(`^[a-z][a-z0-9._-]{0,63}$`)
var eventConflict = errors.New("event sequence conflict")

type nodeEvent = nodeevent.JournalEvent

func validBatch(events []nodeEvent) bool {
	if len(events) == 0 || len(events) > 100 {
		return false
	}
	for i, e := range events {
		if (e.Ref != "" && !hostspec.IsUUID(e.Ref)) || e.Seq <= 0 || (i > 0 && e.Seq != events[i-1].Seq+1) || e.Timestamp <= 0 ||
			!eventName.MatchString(e.Kind) || !eventName.MatchString(e.Source) || e.Data == nil || len(e.Data) > 16 {
			return false
		}
		for k, v := range e.Data {
			if !eventName.MatchString(k) || len(v) > 1024 {
				return false
			}
		}
	}
	return true
}

// The file lock serializes receivers and CLI writers, including concurrent retries.
func openDatabase(path string, readOnly bool) (*bolt.DB, error) {
	return bolt.Open(path, 0600, &bolt.Options{
		ReadOnly: readOnly,
		Timeout:  time.Second,
		OpenFile: func(name string, flags int, mode os.FileMode) (*os.File, error) {
			return os.OpenFile(name, flags|syscall.O_NOFOLLOW, mode)
		},
	})
}

func readDatabase(path string, read func(*bolt.Tx) error) error {
	db, err := openDatabase(path, true)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	defer db.Close()
	return db.View(read)
}

func updateDatabase(path string, update func(*bolt.Tx) error) error {
	db, err := openDatabase(path, false)
	if err != nil {
		return err
	}
	defer db.Close()
	err = db.Update(update)
	if err != nil {
		return err
	}
	// bbolt syncs the data and transaction. Persist the directory entry too.
	dir, err := os.Open(filepath.Dir(path))
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}

func storeEvents(path, id string, events []nodeEvent) error {
	return updateDatabase(path, func(tx *bolt.Tx) error {
		bucket, err := tx.CreateBucketIfNotExists([]byte(id))
		if err != nil {
			return err
		}
		head := bucket.Sequence()
		for _, event := range events {
			seq := uint64(event.Seq)
			key := binary.BigEndian.AppendUint64(nil, seq)
			value, err := json.Marshal(event)
			if err != nil {
				return err
			}
			if seq <= head {
				// Retries can contain an already committed prefix plus new rows.
				if !bytes.Equal(bucket.Get(key), value) {
					return eventConflict
				}
				continue
			}
			if seq != head+1 {
				return eventConflict
			}
			if err := bucket.Put(key, value); err != nil {
				return err
			}
			if err := recordCommand(tx, event); err != nil {
				return err
			}
			if err := projectActivity(tx, event); err != nil {
				return err
			}
			head = seq
		}
		return bucket.SetSequence(head)
	})
}

func (q *mailbox) publish(batch *rpc.Batch) (int64, error) {
	invalid := status.Error(codes.InvalidArgument, "invalid event batch")
	if len(batch.Events) == 0 || len(batch.Events) > 100 {
		return 0, invalid
	}
	events := make([]nodeEvent, 0, len(batch.Events))
	for _, item := range batch.Events {
		if item == nil || len(item.Data) > 16 {
			return 0, invalid
		}
		data := map[string]string{}
		for _, field := range item.Data {
			if _, exists := data[field.GetName()]; exists {
				return 0, invalid
			}
			data[field.GetName()] = field.GetValue()
		}
		events = append(events, nodeEvent{Patch: item.PatchJson, More: item.More, Ref: item.Ref, Seq: item.Seq, Source: item.Source, Kind: item.Kind, Timestamp: item.TsMs, Data: data})
	}
	if !validBatch(events) {
		return 0, invalid
	}
	if err := storeEvents(q.path, q.id, events); err != nil {
		if errors.Is(err, eventConflict) {
			return 0, status.Error(codes.FailedPrecondition, "event gap or conflict")
		}
		return 0, status.Error(codes.Unavailable, "could not commit events")
	}
	for _, e := range events {
		q.deliverResult(e)
	}
	return events[len(events)-1].Seq, nil
}
