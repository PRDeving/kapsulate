package hostspec_test

import (
	"strings"
	"testing"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

func TestHostValues(t *testing.T) {
	id := hostspec.NewUUID()
	if !hostspec.IsUUID(id) || hostspec.IsUUID("./"+id) || hostspec.IsUUID("node-"+id) {
		t.Fatal("only a bare UUID identifies a node")
	}
	if !hostspec.ValidName("Analysis 2.0") || hostspec.ValidName("../demo") || hostspec.ValidName(strings.Repeat("x", 64)) {
		t.Fatal("invalid node name validation")
	}
}

func TestMessageLimitCountsUTF8Bytes(t *testing.T) {
	full := strings.Repeat("€", hostspec.MaxMessageBytes/3)
	if !hostspec.ValidMessage(full) {
		t.Fatal("a full UTF-8 message must fit")
	}
	for _, invalid := range []string{"", " \n", "a\x00b", "\xff", full + "a"} {
		if hostspec.ValidMessage(invalid) {
			t.Errorf("accepted invalid message with %d bytes", len(invalid))
		}
	}
}
