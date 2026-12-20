package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"sync"
	"time"

	bolt "go.etcd.io/bbolt"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	channel "github.com/PRDeving/kapsulate/pkg/nodegateway"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

// Each node has a separate database. A command leaves pending in the same
// transaction that records its acceptance or rejection in the event journal.
var pendingCommands = []byte("pending-commands")
var commandIndex = []byte("command-index")
var activeCommands = []byte("active-commands")

type mailbox struct {
	path, id   string
	wake       chan struct{}
	mu         sync.Mutex
	subscribed bool
	waiters    map[string]chan nodeEvent
}

func newMailbox(path, id string) *mailbox {
	return &mailbox{path: path, id: id, wake: make(chan struct{}, 1), waiters: make(map[string]chan nodeEvent)}
}

func (q *mailbox) enqueue(text string) (string, <-chan nodeEvent, error) {
	return q.submit(&rpc.Command{Action: &rpc.Command_Send{Send: text}})
}

func (q *mailbox) submit(command *rpc.Command) (string, <-chan nodeEvent, error) {
	if command.Id == "" {
		command.Id = hostspec.NewUUID()
	}
	id := command.Id
	result := make(chan nodeEvent, 1)
	q.mu.Lock()
	q.waiters[id] = result
	q.mu.Unlock()
	if err := q.persist(command, false); err != nil {
		q.forget(id)
		return "", nil, err
	}
	return id, result, nil
}

// A remote receipt acknowledges durable dispatch. The node's terminal event
// returns independently through the journal, even after a daemon restart.
func (q *mailbox) sendRemote(request, message string) error {
	return q.persist(&rpc.Command{Id: request, Action: &rpc.Command_Send{Send: message}}, true)
}

func (q *mailbox) persist(command *rpc.Command, remote bool) error {
	id := command.Id
	err := updateDatabase(q.path, func(tx *bolt.Tx) error {
		if remote {
			seen, err := tx.CreateBucketIfNotExists([]byte("remote-sends"))
			if err != nil {
				return err
			}
			sum := sha256.Sum256([]byte(command.GetSend()))
			if old := seen.Get([]byte(id)); old != nil {
				if !bytes.Equal(old, sum[:]) {
					return eventConflict
				}
				return nil
			}
			if err := seen.Put([]byte(id), sum[:]); err != nil {
				return err
			}
		}
		pending, err := tx.CreateBucketIfNotExists(pendingCommands)
		if err != nil {
			return err
		}
		index, err := tx.CreateBucketIfNotExists(commandIndex)
		if err != nil {
			return err
		}
		seq, err := pending.NextSequence()
		if err != nil {
			return err
		}
		key := binary.BigEndian.AppendUint64(nil, seq)
		if err := index.Put([]byte(id), key); err != nil {
			return err
		}
		cmd, err := proto.Marshal(command)
		if err != nil {
			return err
		}
		return pending.Put(key, cmd)
	})
	if err != nil {
		return err
	}
	select {
	case q.wake <- struct{}{}:
	default:
	}
	return nil
}

func (q *mailbox) forget(id string) { q.mu.Lock(); defer q.mu.Unlock(); delete(q.waiters, id) }

func recordCommand(tx *bolt.Tx, event nodeEvent) error {
	switch event.Kind {
	case "command.accepted", "command.rejected", "command.started", "command.completed", "command.failed":
	default:
		return nil
	}
	id := event.Ref
	if !hostspec.IsUUID(id) || event.Source != "runtime" {
		return eventConflict
	}
	key := []byte(id)
	active, err := tx.CreateBucketIfNotExists(activeCommands)
	if err != nil {
		return err
	}
	switch event.Kind {
	case "command.accepted", "command.rejected":
		pending := tx.Bucket(pendingCommands)
		index := tx.Bucket(commandIndex)
		if pending == nil || index == nil || index.Get(key) == nil {
			return eventConflict
		}
		if err := pending.Delete(index.Get(key)); err != nil {
			return err
		}
		if err := index.Delete(key); err != nil {
			return err
		}
		if event.Kind == "command.rejected" {
			return nil
		}
		return active.Put(key, []byte("accepted"))
	case "command.started":
		if string(active.Get(key)) != "accepted" {
			return eventConflict
		}
		return active.Put(key, []byte("started"))
	default:
		if string(active.Get(key)) != "started" {
			return eventConflict
		}
		return active.Delete(key)
	}
}

func (q *mailbox) deliverResult(event nodeEvent) {
	switch event.Kind {
	case "command.rejected", "command.completed", "command.failed":
		q.mu.Lock()
		defer q.mu.Unlock()
		if waiter := q.waiters[event.Ref]; waiter != nil {
			select {
			case waiter <- event:
			default:
			}
		}
	}
}

func (q *mailbox) subscribe(ctx context.Context, send func(*rpc.Command) error) error {
	q.mu.Lock()
	if q.subscribed {
		q.mu.Unlock()
		return status.Error(codes.AlreadyExists, "already subscribed")
	}
	q.subscribed = true
	q.mu.Unlock()
	defer func() { q.mu.Lock(); q.subscribed = false; q.mu.Unlock() }()
	// Each subscription starts at the oldest unacknowledged command. Copy a
	// bounded window in order, then release the database lock before sending.
	const window = 32
	var last uint64
	for {
		var commands []*rpc.Command
		err := readDatabase(q.path, func(tx *bolt.Tx) error {
			pending := tx.Bucket(pendingCommands)
			if pending == nil {
				return nil
			}
			cursor := pending.Cursor()
			start := binary.BigEndian.AppendUint64(nil, last+1)
			for k, v := cursor.Seek(start); k != nil && len(commands) < window; k, v = cursor.Next() {
				cmd := new(rpc.Command)
				if len(k) != 8 || proto.Unmarshal(v, cmd) != nil {
					return errors.New("invalid stored command")
				}
				last = binary.BigEndian.Uint64(k)
				commands = append(commands, cmd)
			}
			return nil
		})
		if err != nil {
			return status.Error(codes.Unavailable, "cannot load commands")
		}
		for _, cmd := range commands {
			if err := send(cmd); err != nil {
				return err
			}
		}
		if len(commands) == window {
			continue
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-q.wake:
		}
	}
}

func waitCommand(ctx context.Context, id string, result <-chan nodeEvent, closed <-chan struct{}, stderr io.Writer) (nodeEvent, error) {
	select {
	case event := <-result:
		if event.Kind == "command.completed" {
			return event, nil
		}
		if msg := event.Data["result"]; msg != "" {
			fmt.Fprintln(stderr, msg)
		}
		return nodeEvent{}, fmt.Errorf("command %s: %s", id, event.Kind)
	case <-closed:
	case <-ctx.Done():
	}
	return nodeEvent{}, errors.New("no acknowledgment. Command " + id + " may still be pending")
}

func (s *nodeStream) authorizeSSH(ctx context.Context, stderr io.Writer) provider.AuthorizeSSH {
	return func(public []byte) (string, error) {
		// Leave ten seconds of clock skew within the guest's 30 s limit.
		deadline := time.Now().Add(20 * time.Second)
		grant := &rpc.OpenSSH{PublicKey: public, ExpiresAt: deadline.Unix()}
		ctx, cancel := context.WithDeadline(ctx, deadline)
		defer cancel()
		id, result, err := s.commands.submit(&rpc.Command{Action: &rpc.Command_OpenSsh{OpenSsh: grant}})
		if err != nil {
			return "", err
		}
		defer s.commands.forget(id)
		event, err := waitCommand(ctx, id, result, s.done, stderr)
		if err != nil {
			return "", fmt.Errorf("could not authorize SSH session: %w", err)
		}
		if time.Now().Unix() >= grant.ExpiresAt {
			return "", errors.New("SSH authorization expired")
		}
		serverKey := event.Data["public_key"]
		if channel.ParseSSHKey(serverKey) == nil {
			return "", errors.New("invalid ephemeral SSH server key")
		}
		return serverKey, nil
	}
}
