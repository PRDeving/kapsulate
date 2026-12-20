package nodegateway

import (
	"context"
	"fmt"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/keepalive"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
)

type TunnelStream = grpc.BidiStreamingServer[rpc.Frame, rpc.Frame]

type Backend struct {
	Tunnel   func(*rpc.Frame, TunnelStream, func(*rpc.Frame) error) error
	Metrics  func(*rpc.Sample) error
	Events   func(*rpc.Batch) (int64, error)
	Commands func(context.Context, func(*rpc.Command) error) error
}

type service struct {
	rpc.UnimplementedEventsServer
	rpc.UnimplementedCommandsServer
	rpc.UnimplementedTunnelsServer
	auth    *Channel
	backend Backend
}

func (c *Channel) Server(b Backend) *grpc.Server {
	server := grpc.NewServer(grpc.Creds(credentials.NewTLS(c.TLS())), grpc.StatsHandler(c),
		grpc.KeepaliveParams(keepalive.ServerParameters{Time: 15 * time.Second, Timeout: 5 * time.Second}),
		grpc.WaitForHandlers(true), grpc.MaxConcurrentStreams(40), grpc.MaxRecvMsgSize(128<<10), grpc.MaxHeaderListSize(8192),
		grpc.UnaryInterceptor(c.unary))
	svc := &service{auth: c, backend: b}
	rpc.RegisterTelemetryServer(server, &telemetryService{service: svc})
	rpc.RegisterEventsServer(server, svc)
	rpc.RegisterCommandsServer(server, svc)
	rpc.RegisterTunnelsServer(server, svc)
	return server
}

func (s *service) receipt(ref string) *rpc.Receipt {
	s.auth.mu.Lock()
	defer s.auth.mu.Unlock()
	return &rpc.Receipt{Id: hostspec.NewUUID(), Ref: ref, Node: s.auth.peer.Node}
}

// The two Publish methods have different request types.
type telemetryService struct {
	rpc.UnimplementedTelemetryServer
	*service
}

func (s *telemetryService) Publish(_ context.Context, req *rpc.Sample) (*rpc.Receipt, error) {
	if proto.Size(req) > 32<<10 {
		return nil, status.Error(codes.ResourceExhausted, "metrics too large")
	}
	if req.Metrics == nil {
		return nil, status.Error(codes.InvalidArgument, "missing metrics")
	}
	if err := s.backend.Metrics(req); err != nil {
		return nil, err
	}
	return s.receipt(req.Id), nil
}

func (s *service) Publish(_ context.Context, req *rpc.Publication) (*rpc.Receipt, error) {
	if req.GetHandshake() != nil {
		// The interceptor verifies identity before enrolling or binding the connection.
		return s.receipt(req.Id), nil
	}
	if req.GetBatch() == nil {
		return nil, status.Error(codes.InvalidArgument, "empty publication")
	}
	seq, err := s.backend.Events(req.GetBatch())
	if err != nil {
		return nil, err
	}
	receipt := s.receipt(req.Id)
	receipt.Ack = &seq
	return receipt, nil
}

func (s *service) Subscribe(req *rpc.Subscription, stream grpc.ServerStreamingServer[rpc.SignedCommand]) error {
	prefix, err := s.auth.authenticate(stream.Context(), rpc.Commands_Subscribe_FullMethodName, req)
	if err != nil {
		return err
	}
	var index uint64
	return s.backend.Commands(stream.Context(), func(command *rpc.Command) error {
		command.Ref = req.Id
		body, err := encode(command)
		if err != nil {
			return err
		}
		index++
		signature := s.auth.sign(prefix, fmt.Sprintf("command:%d", index), body)
		return stream.Send(&rpc.SignedCommand{Command: body, Signature: signature})
	})
}

// Connect authenticates each RPC on its already enrolled mTLS transport.
// Only ready and dial use the signed control sender. Raw bytes use TLS.
func (s *service) Connect(stream TunnelStream) error {
	first, err := stream.Recv()
	if err != nil {
		return err
	}
	prefix, err := s.auth.authenticate(stream.Context(), rpc.Tunnels_Connect_FullMethodName, first)
	if err != nil {
		return err
	}
	if s.backend.Tunnel == nil || !hostspec.IsUUID(first.Ref) || len(first.Signature) != 0 || (!first.GetBind() && !hostspec.IsUUID(first.GetAttach())) {
		return status.Error(codes.InvalidArgument, "invalid tunnel registration")
	}
	var index uint64
	return s.backend.Tunnel(first, stream, func(frame *rpc.Frame) error {
		frame.Ref = first.Ref
		body, err := encode(frame)
		if err != nil {
			return err
		}
		index++
		frame.Signature = s.auth.sign(prefix, fmt.Sprintf("tunnel:%d", index), body)
		return stream.Send(frame)
	})
}
