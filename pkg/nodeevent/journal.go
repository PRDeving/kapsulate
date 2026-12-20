package nodeevent

// JournalEvent is the immutable value stored in the local journal.
// The sequence lives in the bbolt key.
type JournalEvent struct {
	Patch     []byte            `json:"patch,omitempty"`
	More      bool              `json:"more,omitempty"`
	Ref       string            `json:"ref,omitempty"`
	Seq       int64             `json:"-"` // The bbolt key already stores this sequence.
	Source    string            `json:"source"`
	Kind      string            `json:"kind"`
	Timestamp int64             `json:"ts_ms"`
	Data      map[string]string `json:"data"`
}
