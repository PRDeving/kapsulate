package nodegateway

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	collector "go.opentelemetry.io/proto/otlp/collector/metrics/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
	"google.golang.org/protobuf/proto"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

func check(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func keyPair(t *testing.T) ed25519.PrivateKey {
	_, key, err := ed25519.GenerateKey(rand.Reader)
	check(t, err)
	return key
}
func dial(t *testing.T, host *Channel, key ed25519.PrivateKey, b Backend) *grpc.ClientConn {
	listener := bufconn.Listen(1 << 20)
	srv := host.Server(b)
	go srv.Serve(listener)
	t.Cleanup(srv.Stop)
	cert := &x509.Certificate{SerialNumber: big.NewInt(1), NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour)}
	der, err := x509.CreateCertificate(rand.Reader, cert, cert, key.Public(), key)
	check(t, err)
	roots := x509.NewCertPool()
	leaf, err := x509.ParseCertificate(host.host.Certificate[0])
	check(t, err)
	roots.AddCert(leaf)
	cfg := &tls.Config{RootCAs: roots, ServerName: "10.0.2.100", Certificates: []tls.Certificate{{Certificate: [][]byte{der}, PrivateKey: key}}}
	client, err := grpc.NewClient("passthrough:///10.0.2.100:4317", grpc.WithTransportCredentials(credentials.NewTLS(cfg)),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	check(t, err)
	t.Cleanup(func() { client.Close() })
	return client
}

func signed(ctx context.Context, key ed25519.PrivateKey, node, method string, req proto.Message, now int64) (context.Context, string) {
	var nonce [16]byte
	rand.Read(nonce[:])
	prefix := fmt.Sprintf("kapsulate-grpc-v1\n%s\n%s\n%d\n%x\n", node, method, now, nonce)
	data, _ := encode(req)
	sig := ed25519.Sign(key, append([]byte(prefix+"request\n"), data...))
	return metadata.AppendToOutgoingContext(ctx, "kapsulate-node", node, "kapsulate-time", fmt.Sprint(now), "kapsulate-nonce", fmt.Sprintf("%x", nonce), signatureKey, string(sig)), prefix
}

func TestSignedRPCsAndReconnect(t *testing.T) {
	dir := t.TempDir()
	_, token, err := Create(dir, "vm", "10.0.2.100")
	check(t, err)
	host, err := Open(dir, "vm")
	check(t, err)
	key, other := keyPair(t), keyPair(t)
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	b := Backend{
		Metrics: func(sample *rpc.Sample) error {
			if len(sample.GetServices().GetEntries()) != 1 || sample.Services.Entries[0].Port != 3000 {
				return status.Error(codes.InvalidArgument, "missing service")
			}
			return nil
		},
		Events: func(*rpc.Batch) (int64, error) { return 21, nil },
		Commands: func(_ context.Context, send func(*rpc.Command) error) error {
			return send(&rpc.Command{Id: hostspec.NewUUID(), Action: &rpc.Command_Send{Send: "hello"}})
		},
	}
	client := dial(t, host, key, b)
	events := rpc.NewEventsClient(client)
	now := time.Now().Unix()
	call := func(req *rpc.Publication) (context.Context, string) {
		return signed(ctx, key, "vm", rpc.Events_Publish_FullMethodName, req, now)
	}
	post := func(c context.Context, req *rpc.Publication, want codes.Code) {
		t.Helper()
		_, err := events.Publish(c, req)
		if status.Code(err) != want {
			t.Fatalf("expected %v, got %v", want, err)
		}
	}
	batch := &rpc.Publication{Id: hostspec.NewUUID(), Payload: &rpc.Publication_Batch{Batch: &rpc.Batch{}}}
	hello := &rpc.Handshake{PublicKey: key.Public().(ed25519.PublicKey), Token: "wrong"}
	register := &rpc.Publication{Id: hostspec.NewUUID(), Payload: &rpc.Publication_Handshake{Handshake: hello}}
	post(ctx, register, codes.Unauthenticated)
	c, _ := call(batch)
	post(c, batch, codes.FailedPrecondition)
	c, _ = call(register)
	post(c, register, codes.PermissionDenied)
	hello.Token = token
	for _, id := range []string{"", "bad"} {
		register.Id = id
		c, _ = call(register)
		post(c, register, codes.InvalidArgument)
	}
	register.Id = hostspec.NewUUID()
	c, _ = signed(ctx, key, "other", rpc.Events_Publish_FullMethodName, register, now)
	post(c, register, codes.Unauthenticated)
	c, _ = signed(ctx, other, "vm", rpc.Events_Publish_FullMethodName, register, now)
	post(c, register, codes.Unauthenticated)
	c, _ = call(register)
	post(c, batch, codes.Unauthenticated)
	c, _ = signed(ctx, key, "vm", rpc.Events_Publish_FullMethodName, register, now-90)
	post(c, register, codes.Unauthenticated)
	if host.Connected() {
		t.Fatal("unregistered node marked online")
	}
	c, _ = call(register)
	ack, err := events.Publish(c, register)
	check(t, err)
	if !hostspec.IsUUID(ack.Id) || ack.Ref != register.Id || ack.Node != "vm" || ack.Ack != nil {
		t.Fatal(ack)
	}
	if !host.Connected() {
		t.Fatal("handshake did not mark live")
	}
	post(c, register, codes.AlreadyExists)
	// Repeating after a lost response may not replace the pinned identity.
	c, _ = call(register)
	post(c, register, codes.OK)
	hello.PublicKey = other.Public().(ed25519.PublicKey)
	c, _ = call(register)
	post(c, register, codes.InvalidArgument)
	hello.PublicKey = key.Public().(ed25519.PublicKey)
	raw, err := os.ReadFile(filepath.Join(dir, identityFile))
	check(t, err)
	if bytes.Contains(raw, []byte(`"ssh"`)) || bytes.Contains(raw, []byte(token)) || bytes.Contains(raw, []byte("digest")) {
		t.Fatal("bad persisted identity")
	}
	verify := func(prefix, kind string, body, sig []byte) {
		t.Helper()
		if !ed25519.Verify(host.host.PrivateKey.(ed25519.PrivateKey).Public().(ed25519.PublicKey), append([]byte(prefix+kind+"\n"), body...), sig) {
			t.Fatal("invalid host signature")
		}
	}
	c, prefix := call(batch)
	var trailer metadata.MD
	receipt, err := events.Publish(c, batch, grpc.Trailer(&trailer))
	check(t, err)
	body, err := encode(receipt)
	check(t, err)
	if receipt.GetAck() != 21 || receipt.Ref != batch.Id || receipt.Node != "vm" || !hostspec.IsUUID(receipt.Id) {
		t.Fatal(receipt)
	}
	verify(prefix, "response:0", body, []byte(trailer.Get(signatureKey)[0]))
	metrics := rpc.NewTelemetryClient(client)
	req := &rpc.Sample{Id: hostspec.NewUUID(), Metrics: &collector.ExportMetricsServiceRequest{},
		Services: &rpc.ServiceInventory{Entries: []*rpc.TCPService{{Port: 3000, Name: "vite", Source: "native", Loopback: true}}}}
	_, err = metrics.Publish(ctx, req)
	if status.Code(err) != codes.Unauthenticated {
		t.Fatal("unsigned metrics accepted", err)
	}
	c, prefix = signed(ctx, key, "vm", rpc.Telemetry_Publish_FullMethodName, req, now)
	receipt, err = metrics.Publish(c, req, grpc.Trailer(&trailer))
	check(t, err)
	if receipt.Ref != req.Id || receipt.Node != "vm" || !hostspec.IsUUID(receipt.Id) || receipt.Ack != nil {
		t.Fatal(receipt)
	}
	body, err = encode(receipt)
	check(t, err)
	verify(prefix, "response:0", body, []byte(trailer.Get(signatureKey)[0]))
	sub := &rpc.Subscription{Id: hostspec.NewUUID()}
	c, prefix = signed(ctx, key, "vm", rpc.Commands_Subscribe_FullMethodName, sub, now)
	stream, err := rpc.NewCommandsClient(client).Subscribe(c, sub)
	check(t, err)
	command, err := stream.Recv()
	check(t, err)
	verify(prefix, "command:1", command.Command, command.Signature)
	var cmd rpc.Command
	check(t, proto.Unmarshal(command.Command, &cmd))
	if cmd.Ref != sub.Id || !hostspec.IsUUID(cmd.Id) {
		t.Fatal("invalid command identity")
	}
	client.Close()
	for i := 0; i < 100 && host.Connected(); i++ {
		time.Sleep(10 * time.Millisecond)
	}
	if host.Connected() {
		t.Fatal("stale live state")
	}
	fresh, err := Open(dir, "vm")
	check(t, err)
	events = rpc.NewEventsClient(dial(t, fresh, key, b))
	c, _ = call(batch)
	post(c, batch, codes.FailedPrecondition)
	hello.Token = ""
	c, _ = call(register)
	post(c, register, codes.OK)
	intruder := rpc.NewEventsClient(dial(t, fresh, other, b))
	c, _ = signed(ctx, other, "vm", rpc.Events_Publish_FullMethodName, register, now)
	if _, err := intruder.Publish(c, register); err == nil {
		t.Fatal("accepted another TLS key")
	}
}

func TestInvitationExpiry(t *testing.T) {
	dir := t.TempDir()
	_, token, err := Create(dir, "vm", "10.0.2.100")
	check(t, err)
	host, err := Open(dir, "vm")
	check(t, err)
	key := keyPair(t).Public().(ed25519.PublicKey)
	host.peer.Expires = time.Now().Unix() - 1
	if err := host.enroll(key, &rpc.Handshake{PublicKey: key, Token: token}); status.Code(err) != codes.PermissionDenied {
		t.Fatal(err)
	}
}

func TestTunnelConnectionIsBoundToOneGrant(t *testing.T) {
	dir := t.TempDir()
	_, token, err := Create(dir, "vm", "10.0.2.100")
	check(t, err)
	host, err := Open(dir, "vm")
	check(t, err)
	key := keyPair(t)
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	backend := Backend{Tunnel: func(_ *rpc.Frame, _ TunnelStream, send func(*rpc.Frame) error) error {
		return send(&rpc.Frame{Id: hostspec.NewUUID(), Payload: &rpc.Frame_Ready{Ready: true}})
	}}
	main, data := dial(t, host, key, backend), dial(t, host, key, backend)
	now := time.Now().Unix()
	handshake := func(client *grpc.ClientConn, token, tunnel string, want codes.Code) {
		t.Helper()
		req := &rpc.Publication{Id: hostspec.NewUUID(), Payload: &rpc.Publication_Handshake{Handshake: &rpc.Handshake{PublicKey: key.Public().(ed25519.PublicKey), Token: token, Tunnel: tunnel}}}
		c, _ := signed(ctx, key, "vm", rpc.Events_Publish_FullMethodName, req, now)
		_, err := rpc.NewEventsClient(client).Publish(c, req)
		if status.Code(err) != want {
			t.Fatalf("handshake: want %v, got %v", want, err)
		}
	}
	bind := func(client *grpc.ClientConn, ref string, unsigned bool, want codes.Code) {
		t.Helper()
		first := &rpc.Frame{Id: hostspec.NewUUID(), Ref: ref, Payload: &rpc.Frame_Bind{Bind: true}}
		c, prefix := signed(ctx, key, "vm", rpc.Tunnels_Connect_FullMethodName, first, now)
		if unsigned {
			c = ctx
		}
		stream, err := rpc.NewTunnelsClient(client).Connect(c)
		check(t, err)
		check(t, stream.Send(first))
		check(t, stream.CloseSend())
		frame, err := stream.Recv()
		if status.Code(err) != want {
			t.Fatalf("bind: want %v, got %v", want, err)
		}
		if err != nil {
			return
		}
		signature := frame.Signature
		frame.Signature = nil
		body, err := encode(frame)
		check(t, err)
		peer := host.host.PrivateKey.(ed25519.PrivateKey).Public().(ed25519.PublicKey)
		if !frame.GetReady() || frame.Ref != ref || !ed25519.Verify(peer, append([]byte(prefix+"tunnel:1\n"), body...), signature) {
			t.Fatal("invalid tunnel response")
		}
	}
	id := hostspec.NewUUID()
	handshake(main, token, "", codes.OK)
	bind(main, id, false, codes.PermissionDenied)
	bind(data, id, false, codes.FailedPrecondition)
	handshake(data, "", id, codes.OK)
	handshake(data, "", "", codes.PermissionDenied)
	bind(data, id, true, codes.Unauthenticated)
	bind(data, hostspec.NewUUID(), false, codes.PermissionDenied)
	bind(data, id, false, codes.OK)
	host.mu.Lock()
	for i := 0; i < 3840; i++ {
		host.nonces[fmt.Sprint(i)] = now + 60
	}
	host.mu.Unlock()
	bind(data, id, false, codes.ResourceExhausted)
	handshake(main, "", "", codes.OK)
	host.mu.Lock()
	defer host.mu.Unlock()
	if host.active != 1 {
		t.Fatalf("management connections: %d", host.active)
	}
}
