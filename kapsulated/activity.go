package main

import (
	"encoding/json"
	"strconv"
	"time"

	bolt "go.etcd.io/bbolt"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

// The journal, command queues and activity projection commit together. Only new
// events reach this function, so a replay cannot extend the grace period.
var activityBucket = []byte("activity")
var activityKey = []byte("current")

type activity struct {
	CommandsPending bool `json:"-"`
	Epoch           string
	IdleSince       int64
	RetryAt         int64
	Monitors        map[string]int64
}

func (a *activity) next() int64 {
	next := a.RetryAt
	for _, at := range a.Monitors {
		if at == 0 { // first run is already due
			return 1
		}
		if next == 0 || at < next {
			next = at
		}
	}
	return next
}

func activityEvent(source, kind string) bool {
	if source != "runtime" {
		return false
	}
	switch kind {
	case "monitor.reset", "monitor.scheduled", "monitor.unscheduled", "runtime.idle", "runtime.busy", "runtime.unknown":
		return true
	}
	return false
}

func readActivity(tx *bolt.Tx, a *activity) error {
	if b := tx.Bucket(activityBucket); b != nil {
		if v := b.Get(activityKey); v != nil {
			return json.Unmarshal(v, a)
		}
	}
	return nil
}

func projectActivity(tx *bolt.Tx, e nodeEvent) error {
	if !activityEvent(e.Source, e.Kind) {
		return nil
	}
	var a activity
	if err := readActivity(tx, &a); err != nil {
		return err
	}
	key := e.Data["monitor"] + "/" + e.Data["hook"]
	switch e.Kind {
	case "monitor.reset":
		a = activity{}
	case "monitor.scheduled", "monitor.unscheduled":
		if e.Data["monitor"] == "" || e.Data["hook"] == "" {
			return eventConflict
		}
		if e.Kind == "monitor.unscheduled" {
			delete(a.Monitors, key)
		} else {
			at, err := strconv.ParseInt(e.Data["next_run_ms"], 10, 64)
			if err != nil || at < 0 {
				return eventConflict
			}
			if a.Monitors == nil {
				a.Monitors = make(map[string]int64)
			}
			a.Monitors[key] = at
		}
	case "runtime.busy", "runtime.unknown":
		a.Epoch, a.IdleSince, a.RetryAt = "", 0, 0
	case "runtime.idle":
		epoch := e.Data["epoch"]
		if !hostspec.IsUUID(epoch) {
			return eventConflict
		}
		if a.Epoch != epoch {
			a.IdleSince = time.Now().UnixMilli()
		}
		a.Epoch, a.RetryAt = epoch, 0
		if raw := e.Data["retry_at_ms"]; raw != "" {
			at, err := strconv.ParseInt(raw, 10, 64)
			if err != nil || at <= 0 {
				return eventConflict
			}
			a.RetryAt = at
		}
	}
	b, err := tx.CreateBucketIfNotExists(activityBucket)
	if err != nil {
		return err
	}
	data, err := json.Marshal(a)
	if err != nil {
		return err
	}
	return b.Put(activityKey, data)
}

func (m machine) activity() (a activity, err error) {
	err = readDatabase(m.path("events.db"), func(tx *bolt.Tx) error {
		for _, key := range [][]byte{pendingCommands, activeCommands} {
			if b := tx.Bucket(key); b != nil {
				if k, _ := b.Cursor().First(); k != nil {
					a.CommandsPending = true
					return nil
				}
			}
		}
		return readActivity(tx, &a)
	})
	return
}
