package aistudio

import (
	"crypto/sha1"
	"encoding/hex"
	"fmt"
	"strings"
	"time"

	"github.com/Mag1cFall/AIStudio2API/internal/camoufoxnative"
)

const aiStudioOrigin = "https://aistudio.google.com"

func isSigningCookie(name string) bool {
	switch name {
	case "SAPISID", "__Secure-1PAPISID", "1PAPISID", "__Secure-3PAPISID", "3PAPISID":
		return true
	}
	return false
}

func validSigningValue(value string) bool {
	switch strings.ToLower(strings.TrimSpace(value)) {
	case "", "deleted", "null", "none", "undefined":
		return false
	}
	return true
}

func (state StorageState) signingValue(now time.Time, names ...string) string {
	for _, name := range names {
		if value, ok := state.CookieValue(name, aiStudioOrigin+"/", now); ok && validSigningValue(value) {
			return value
		}
	}
	return ""
}

// SigningAnchor returns the primary credential used for account isolation and signing.
func (state StorageState) SigningAnchor(now time.Time) string {
	return state.signingValue(now, "SAPISID", "__Secure-3PAPISID", "3PAPISID", "__Secure-1PAPISID", "1PAPISID")
}

// Signer 为 AI Studio 请求生成三段 SAPISID 授权头
type Signer struct{}

// NewSigner 创建 AI Studio 官方来源的签名器
func NewSigner() *Signer {
	return &Signer{}
}

// Authorization 使用当前时间生成授权头
func (s *Signer) Authorization(state StorageState) (string, error) {
	return s.AuthorizationAt(state, time.Now())
}

// AuthorizationAt 使用指定时间生成授权头
func (s *Signer) AuthorizationAt(state StorageState, now time.Time) (string, error) {
	timestamp := now.Unix()
	fallbackVal := state.SigningAnchor(now)
	if fallbackVal == "" {
		return "", fmt.Errorf("%w: storage state 缺少有效 Cookie: SAPISID", camoufoxnative.ErrAuthenticationRequired)
	}
	signatureCookies := []struct{ label, value string }{
		{"SAPISIDHASH", fallbackVal},
		{"SAPISID1PHASH", state.signingValue(now, "__Secure-1PAPISID", "1PAPISID")},
		{"SAPISID3PHASH", state.signingValue(now, "__Secure-3PAPISID", "3PAPISID")},
	}
	parts := make([]string, 0, len(signatureCookies))
	for _, item := range signatureCookies {
		value := item.value
		if value == "" {
			value = fallbackVal
		}
		source := fmt.Sprintf("%d %s %s", timestamp, value, aiStudioOrigin)
		digest := sha1.Sum([]byte(source))
		parts = append(parts, fmt.Sprintf("%s %d_%s", item.label, timestamp, hex.EncodeToString(digest[:])))
	}
	return strings.Join(parts, " "), nil
}
