// Package nodegateway binds a single VM's signing identity to a host.
package nodegateway

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/pem"
	"errors"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/PRDeving/kapsulate/pkg/nodegateway/rpc"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

const identityFile = "identity.json"

type identity struct {
	Node    string            `json:"node"`
	Digest  []byte            `json:"digest,omitempty"`
	Expires int64             `json:"expires,omitempty"`
	Public  ed25519.PublicKey `json:"public,omitempty"`
}

type Channel struct {
	dir    string
	host   tls.Certificate
	mu     sync.Mutex
	peer   identity
	active int
	nonces map[string]int64
}

// Create generates only the host's half of the relationship.
func Create(dir, id, ip string) (cert []byte, token string, err error) {
	public, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return nil, "", err
	}
	now := time.Now()
	template := &x509.Certificate{
		SerialNumber: new(big.Int).SetBytes(public[:16]), Subject: pkix.Name{CommonName: "kapsulate-" + id},
		NotBefore: now.Add(-24 * time.Hour), NotAfter: now.AddDate(10, 0, 0),
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		BasicConstraintsValid: true, IPAddresses: []net.IP{net.ParseIP(ip)},
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, public, private)
	if err != nil {
		return nil, "", err
	}
	cert = pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	key, err := x509.MarshalPKCS8PrivateKey(private)
	if err != nil {
		return nil, "", err
	}
	if err = files.WritePrivate(filepath.Join(dir, "host.key"), pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: key})); err != nil {
		return nil, "", err
	}
	if err = files.WritePrivate(filepath.Join(dir, "host.crt"), cert); err != nil {
		return nil, "", err
	}
	var secret [32]byte
	if _, err = rand.Read(secret[:]); err != nil {
		return nil, "", err
	}
	token = base64.RawURLEncoding.EncodeToString(secret[:])
	digest := sha256.Sum256([]byte(token))
	err = files.WriteJSON(filepath.Join(dir, identityFile), identity{Node: id, Digest: digest[:], Expires: now.Add(5 * time.Minute).Unix()})
	return cert, token, err
}

func readIdentity(dir, id string) (identity, error) {
	var p identity
	if err := files.ReadJSON(filepath.Join(dir, identityFile), &p); err != nil {
		return p, err
	}
	registered := len(p.Public) == ed25519.PublicKeySize && len(p.Digest) == 0 && p.Expires == 0
	pending := len(p.Public) == 0 && len(p.Digest) == sha256.Size && p.Expires > 0
	if p.Node != id || !(registered || pending) {
		return p, errors.New("inconsistent node identity")
	}
	return p, nil
}

func Open(dir, id string) (*Channel, error) {
	p, err := readIdentity(dir, id)
	if err != nil {
		return nil, err
	}
	pair, err := tls.LoadX509KeyPair(filepath.Join(dir, "host.crt"), filepath.Join(dir, "host.key"))
	if err != nil {
		return nil, err
	}
	if _, ok := pair.PrivateKey.(ed25519.PrivateKey); !ok {
		return nil, errors.New("invalid host key")
	}
	return &Channel{dir: dir, host: pair, peer: p, nonces: map[string]int64{}}, nil
}

// TLS proves possession. Before the pin exists, access is limited to enrollment.
func (c *Channel) TLS() *tls.Config {
	return &tls.Config{Certificates: []tls.Certificate{c.host}, MinVersion: tls.VersionTLS13,
		ClientAuth: tls.RequireAnyClientCert, SessionTicketsDisabled: true,
		VerifyConnection: func(cs tls.ConnectionState) error {
			if len(cs.PeerCertificates) != 1 {
				return errors.New("a node certificate is required")
			}
			key, ok := cs.PeerCertificates[0].PublicKey.(ed25519.PublicKey)
			c.mu.Lock()
			defer c.mu.Unlock()
			if !ok || (len(c.peer.Public) > 0 && !bytes.Equal(c.peer.Public, key)) {
				return errors.New("unknown node identity")
			}
			return nil
		},
	}
}

// ParseSSHKey accepts a canonical OpenSSH Ed25519 key without options or comments.
func ParseSSHKey(line string) ed25519.PublicKey {
	const prefix = "\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
	encoded, ok := strings.CutPrefix(line, "ssh-ed25519 ")
	raw, err := base64.StdEncoding.DecodeString(encoded)
	if !ok || err != nil || len(raw) != len(prefix)+ed25519.PublicKeySize || !bytes.HasPrefix(raw, []byte(prefix)) || base64.StdEncoding.EncodeToString(raw) != encoded {
		return nil
	}
	return raw[len(prefix):]
}

// Enrolled reports completion of the guest setup and first signed handshake.
func (c *Channel) Enrolled() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.peer.Public) > 0
}

// Called under mu. A lost response can be acknowledged again only to the same
// proven key pair. Neither an expired nor a consumed invitation can replace it.
func (c *Channel) enroll(key ed25519.PublicKey, req *rpc.Handshake) error {
	if !bytes.Equal(req.PublicKey, key) {
		return status.Error(codes.InvalidArgument, "invalid public key")
	}
	if len(c.peer.Public) > 0 {
		if !bytes.Equal(key, c.peer.Public) {
			return status.Error(codes.PermissionDenied, "identity already registered")
		}
	} else {
		hash := sha256.Sum256([]byte(req.Token))
		if time.Now().Unix() >= c.peer.Expires || subtle.ConstantTimeCompare(c.peer.Digest, hash[:]) != 1 {
			return status.Error(codes.PermissionDenied, "invalid invitation")
		}
		registered := identity{Node: c.peer.Node, Public: key}
		if err := files.WriteJSON(filepath.Join(c.dir, identityFile), registered); err != nil {
			return status.Error(codes.Unavailable, "identity storage unavailable")
		}
		c.peer = registered
	}
	// Persist the atomic replacement before acknowledging it, including on retry.
	for _, name := range []string{identityFile, "."} {
		f, err := os.Open(filepath.Join(c.dir, name))
		if err != nil {
			return status.Error(codes.Unavailable, "identity storage unavailable")
		}
		err = f.Sync()
		f.Close()
		if err != nil {
			return status.Error(codes.Unavailable, "identity storage unavailable")
		}
	}
	return nil
}
