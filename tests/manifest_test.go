package tests

import (
	"crypto/ed25519"
	"encoding/base64"
	"os"
	"testing"
)

func TestLocalManifestSignature(t *testing.T) {
	// This development key is pinned separately in the local pairing build.
	key, err := base64.StdEncoding.DecodeString("7vbXN/DNM8LuveYNY7TKt2RprUBYr1OvmruzU7sXawU=")
	if err != nil || len(key) != ed25519.PublicKeySize {
		t.Fatal("invalid development key")
	}
	data, err := os.ReadFile("../manifest.yml")
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := os.ReadFile("../manifest.yml.sig")
	if err != nil {
		t.Fatal(err)
	}
	sig, err := base64.StdEncoding.Strict().DecodeString(string(encoded))
	if err != nil || !ed25519.Verify(key, data, sig) {
		t.Fatal("invalid manifest signature")
	}
}
