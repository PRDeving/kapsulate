package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"errors"
	"io"
	"path/filepath"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

func TestConsoleOpensOnlyAfterMatchingCompletion(t *testing.T) {
	for _, terminal := range []string{"completed", "failed", "rejected"} {
		t.Run(terminal, func(t *testing.T) {
			q := newMailbox(filepath.Join(t.TempDir(), "events.db"), hostspec.NewUUID())
			stream := &nodeStream{commands: q, done: make(chan struct{})}
			key := bytes.Repeat([]byte{9}, 32)
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			result := make(chan error, 1)
			serverKey := "ssh-ed25519 " + base64.StdEncoding.EncodeToString(append([]byte("\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"), bytes.Repeat([]byte{7}, 32)...))
			go func() {
				got, err := stream.authorizeSSH(ctx, io.Discard)(key)
				if err == nil && got != serverKey {
					err = errors.New("incorrect session key")
				}
				result <- err
			}()
			var id string
			stop := errors.New("captured")
			err := q.subscribe(ctx, func(cmd *rpc.Command) error {
				id = cmd.Id
				grant := cmd.GetOpenSsh()
				if grant == nil || !bytes.Equal(grant.PublicKey, key) || grant.ExpiresAt <= time.Now().Unix() || grant.ExpiresAt > time.Now().Unix()+20 {
					t.Fatal("missing or unbounded grant")
				}
				return stop
			})
			if err != stop {
				t.Fatal(err)
			}
			phases := []string{"accepted", "started", terminal}
			if terminal == "rejected" {
				phases = phases[2:]
			}
			for i, phase := range phases {
				select {
				case <-result:
					t.Fatal("authorization resolved before terminal event")
				default:
				}
				b := batch(int64(i + 1))
				e := b.Events[0]
				e.Kind = "command." + phase
				e.Source = "runtime"
				e.Ref = id
				if phase == "completed" {
					e.Data = []*rpc.Attribute{{Name: "public_key", Value: serverKey}}
				}
				_, err = q.publish(b)
				must(t, err)
			}
			if err := <-result; (err == nil) != (terminal == "completed") {
				t.Fatalf("unexpected result %v", err)
			}
		})
	}
}
