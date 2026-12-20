package nodegateway

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"fmt"
	"strconv"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/peer"
	"google.golang.org/grpc/stats"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

// An enrollment survives reboots. Permission to publish or subscribe is scoped
// to one authenticated HTTP/2 connection and starts with its signed handshake.
type connectionKey struct{}
type connection struct {
	live, closed bool
	tunnel       string
}

func (c *Channel) TagConn(ctx context.Context, _ *stats.ConnTagInfo) context.Context {
	return context.WithValue(ctx, connectionKey{}, new(connection))
}
func (c *Channel) HandleConn(ctx context.Context, event stats.ConnStats) {
	if _, ok := event.(*stats.ConnEnd); !ok {
		return
	}
	conn := ctx.Value(connectionKey{}).(*connection)
	c.mu.Lock()
	defer c.mu.Unlock()
	conn.closed = true
	if conn.live && conn.tunnel == "" {
		c.active--
		conn.live = false
	}
}
func (*Channel) TagRPC(ctx context.Context, _ *stats.RPCTagInfo) context.Context { return ctx }
func (*Channel) HandleRPC(context.Context, stats.RPCStats)                       {}
func (c *Channel) Connected() bool                                               { c.mu.Lock(); defer c.mu.Unlock(); return c.active > 0 }

func encode(m proto.Message) ([]byte, error) {
	return proto.MarshalOptions{Deterministic: true}.Marshal(m)
}

const signatureKey = "kapsulate-signature-bin"

func (c *Channel) sign(prefix, kind string, body []byte) []byte {
	return ed25519.Sign(c.host.PrivateKey.(ed25519.PrivateKey), append([]byte(prefix+kind+"\n"), body...))
}

func (c *Channel) authenticate(ctx context.Context, method string, req proto.Message) (string, error) {
	denied := status.Error(codes.Unauthenticated, "invalid node signature")
	conn, ok := ctx.Value(connectionKey{}).(*connection)
	if !ok {
		return "", denied
	}
	p, ok := peer.FromContext(ctx)
	if !ok {
		return "", denied
	}
	tlsInfo, ok := p.AuthInfo.(credentials.TLSInfo)
	if !ok || len(tlsInfo.State.PeerCertificates) != 1 {
		return "", denied
	}
	key, ok := tlsInfo.State.PeerCertificates[0].PublicKey.(ed25519.PublicKey)
	if !ok || len(key) != ed25519.PublicKeySize {
		return "", denied
	}
	md, _ := metadata.FromIncomingContext(ctx)
	field := func(name string) string {
		values := md.Get(name)
		if len(values) != 1 {
			return ""
		}
		return values[0]
	}
	node, created, nonce := field("kapsulate-node"), field("kapsulate-time"), field("kapsulate-nonce")
	now := time.Now().Unix()
	timestamp, err := strconv.ParseInt(created, 10, 64)
	if err != nil || len(created) != 10 || timestamp <= now-60 || timestamp > now+10 || len(nonce) != 32 {
		return "", denied
	}
	if _, err := hex.DecodeString(nonce); err != nil {
		return "", denied
	}
	prefix := fmt.Sprintf("kapsulate-grpc-v1\n%s\n%s\n%s\n%s\n", node, method, created, nonce)
	body, err := encode(req)
	if err != nil || !ed25519.Verify(key, append([]byte(prefix+"request\n"), body...), []byte(field(signatureKey))) {
		return "", denied
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if conn.closed || node != c.peer.Node || (len(c.peer.Public) > 0 && !bytes.Equal(key, c.peer.Public)) {
		return "", denied
	}
	for n, deadline := range c.nonces {
		if deadline <= now {
			delete(c.nonces, n)
		}
	}
	if _, used := c.nonces[nonce]; used {
		return "", status.Error(codes.AlreadyExists, "replayed RPC")
	}
	// A burst of new TCP clients must leave room for management RPCs.
	limit := 4096
	if method == rpc.Tunnels_Connect_FullMethodName {
		limit -= 256
	}
	if len(c.nonces) >= limit {
		return "", status.Error(codes.ResourceExhausted, "too many requests")
	}
	c.nonces[nonce] = timestamp + 60
	message, ok := req.(interface{ GetId() string })
	if !ok || !hostspec.IsUUID(message.GetId()) {
		return prefix, status.Error(codes.InvalidArgument, "missing or invalid message ID")
	}
	if publication, ok := req.(*rpc.Publication); ok && publication.GetHandshake() != nil {
		if len(body) > 4096 {
			return prefix, status.Error(codes.InvalidArgument, "invalid handshake")
		}
		hello := publication.GetHandshake()
		if conn.live && hello.Tunnel != conn.tunnel {
			return prefix, status.Error(codes.PermissionDenied, "connection cannot change roles")
		}
		if hello.Tunnel != "" && (!hostspec.IsUUID(hello.Tunnel) || len(c.peer.Public) == 0 || hello.Token != "") {
			return prefix, status.Error(codes.PermissionDenied, "invalid tunnel handshake")
		}
		if err := c.enroll(key, hello); err != nil {
			return prefix, err
		}
		if !conn.live {
			conn.live = true
			conn.tunnel = hello.Tunnel
			if conn.tunnel == "" {
				c.active++
			}
		}
	} else if !conn.live {
		return prefix, status.Error(codes.FailedPrecondition, "handshake required")
	} else if frame, ok := req.(*rpc.Frame); ok {
		if conn.tunnel == "" || frame.Ref != conn.tunnel {
			return prefix, status.Error(codes.PermissionDenied, "wrong tunnel transport")
		}
	} else if conn.tunnel != "" {
		return prefix, status.Error(codes.PermissionDenied, "management transport required")
	}
	return prefix, nil
}

func (c *Channel) unary(ctx context.Context, req any, info *grpc.UnaryServerInfo, next grpc.UnaryHandler) (any, error) {
	prefix, err := c.authenticate(ctx, info.FullMethod, req.(proto.Message))
	if prefix == "" {
		return nil, err
	}
	var response any
	var body []byte
	if err == nil {
		response, err = next(ctx, req)
	}
	if err == nil {
		body, err = encode(response.(proto.Message))
		if err != nil {
			return nil, status.Error(codes.Internal, "cannot encode response")
		}
	}
	sig := c.sign(prefix, fmt.Sprintf("response:%d", status.Code(err)), body)
	if e := grpc.SetTrailer(ctx, metadata.Pairs(signatureKey, string(sig))); e != nil {
		return nil, e
	}
	return response, err
}
