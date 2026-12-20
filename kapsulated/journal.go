package main

import (
	"bytes"
	"encoding/binary"
	"github.com/PRDeving/kapsulate/pkg/delegation"
	bolt "go.etcd.io/bbolt"
)

// Copy before leaving the transaction. Neither the VM writer nor inventory
// reporting should wait on a remote acknowledgement.
func journalBatch(n nodeStatus, after uint64) ([]delegation.Entry, error) {
	var batch []delegation.Entry
	err := readDatabase(n.journal, func(tx *bolt.Tx) error {
		b := tx.Bucket([]byte(n.ID))
		if b == nil {
			return nil
		}
		c := b.Cursor()
		size := 0
		for k, v := c.Seek(binary.BigEndian.AppendUint64(nil, after+1)); k != nil; k, v = c.Next() {
			seq := binary.BigEndian.Uint64(k)
			if seq != after+1 {
				return eventConflict
			}
			if len(batch) == 100 || size+len(v) > 900<<10 {
				break
			}
			batch = append(batch, delegation.Entry{Seq: seq, Event: bytes.Clone(v)})
			after = seq
			size += len(v)
		}
		return nil
	})
	return batch, err
}
