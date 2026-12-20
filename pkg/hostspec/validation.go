// Package hostspec defines the values accepted by both hosts and the control plane.
package hostspec

import (
	"crypto/rand"
	"fmt"
	"regexp"
	"strings"
	"unicode/utf8"
)

const MaxMessageBytes = 3 * 1024 * 1024

func ValidMessage(message string) bool {
	return len(message) <= MaxMessageBytes && strings.TrimSpace(message) != "" && !strings.ContainsRune(message, 0) && utf8.ValidString(message)
}

func IsUUID(value string) bool { return nodeUUID.MatchString(value) }

var nodeUUID = regexp.MustCompile(`(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

var displayName = regexp.MustCompile(`^[\p{L}\p{N}_][\p{L}\p{N}_ .-]{0,62}$`)

func ValidName(name string) bool { return displayName.MatchString(name) }

func NewUUID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(err)
	}
	b[6] = b[6]&15 | 64
	b[8] = b[8]&63 | 128
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[:4], b[4:6], b[6:8], b[8:10], b[10:])
}
