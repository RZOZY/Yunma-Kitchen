package aistudio

import (
	"context"
	"crypto/sha1"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/Mag1cFall/AIStudio2API/internal/camoufoxnative"
	"github.com/Mag1cFall/AIStudio2API/internal/waa"
)

func newTestClientNoRedirect(srv *httptest.Server) *http.Client {
	client := srv.Client()
	client.CheckRedirect = func(_ *http.Request, _ []*http.Request) error {
		return http.ErrUseLastResponse
	}
	return client
}

func TestLoadPageDiagnostics(t *testing.T) {
	t.Run("servicerestricted redirect", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			http.Redirect(w, r, "https://myaccount.google.com/restrictions/200?hl=en", http.StatusFound)
		}))
		defer srv.Close()

		rt := &goWAARuntime{client: newTestClientNoRedirect(srv), pageURL: srv.URL + "/prompts/new_chat"}
		_, err := rt.loadPage(context.Background())
		if err == nil || !strings.Contains(err.Error(), "servicerestricted") {
			t.Fatalf("expected servicerestricted error, got %v", err)
		}
	})

	t.Run("available regions redirect", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			http.Redirect(w, r, "https://aistudio.google.com/docs/available-regions", http.StatusFound)
		}))
		defer srv.Close()

		rt := &goWAARuntime{client: newTestClientNoRedirect(srv), pageURL: srv.URL + "/prompts/new_chat"}
		_, err := rt.loadPage(context.Background())
		if !errors.Is(err, camoufoxnative.ErrRegionNotSupported) {
			t.Fatalf("expected ErrRegionNotSupported, got %v", err)
		}
	})

	t.Run("missing WIu0Nc includes title", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte("<html><head><title>Account Restricted</title></head><body>no key</body></html>"))
		}))
		defer srv.Close()

		rt := &goWAARuntime{client: srv.Client(), pageURL: srv.URL + "/prompts/new_chat"}
		_, err := rt.loadPage(context.Background())
		if err == nil || !strings.Contains(err.Error(), "Account Restricted") {
			t.Fatalf("expected title in error, got %v", err)
		}
	})
}

type fixtureTransport func(*http.Request) (*http.Response, error)

func (f fixtureTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req)
}

func fixtureResponse(status int, body string) *http.Response {
	return &http.Response{StatusCode: status, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(body))}
}

func fixtureSigningState() StorageState {
	return StorageState{Cookies: []StateCookie{
		{Name: "SAPISID", Value: "primary", Domain: ".google.com", Path: "/", Secure: true, Expires: -1},
		{Name: "__Secure-1PAPISID", Value: "first", Domain: ".google.com", Path: "/", Secure: true, Expires: -1},
		{Name: "__Secure-3PAPISID", Value: "third", Domain: ".google.com", Path: "/", Secure: true, Expires: -1},
	}}
}

func TestLoadPageExtractsWIZAndAcceptsTerms(t *testing.T) {
	ctx := context.Background()
	rt := &goWAARuntime{pageURL: aiStudioOrigin + "/prompts/new_chat", storage: fixtureSigningState()}
	var calls []string
	rt.client = &http.Client{Transport: fixtureTransport(func(req *http.Request) (*http.Response, error) {
		if req.URL.String() == rt.pageURL && req.Method == http.MethodGet {
			return fixtureResponse(200, `<script>window.WIZ_global_data={"WIu0Nc": "fixture-key","oPEP7c":"user@example.test","QrtxK":12345}</script>`), nil
		}
		if req.Method != http.MethodPost || req.Header.Get("X-Goog-Api-Key") != "fixture-key" {
			return nil, fmt.Errorf("unexpected RPC method or API key")
		}
		method := strings.TrimPrefix(req.URL.String(), makerSuiteRPCURL)
		calls = append(calls, method)
		body, err := io.ReadAll(req.Body)
		_ = req.Body.Close()
		if err != nil {
			return nil, err
		}
		switch method {
		case "GetUserPreferences":
			if string(body) != "[]" {
				return nil, fmt.Errorf("unexpected RPC payload %s", body)
			}
			if len(calls) == 1 {
				return fixtureResponse(403, `{"error":"AcceptTerms required: terms of service"}`), nil
			}
			return fixtureResponse(200, `["ok"]`), nil
		case "AcceptTerms":
			if string(body) != "[true]" && string(body) != "[]" {
				return nil, fmt.Errorf("unexpected terms payload %s", body)
			}
			return fixtureResponse(200, "[]"), nil
		}
		return nil, fmt.Errorf("unexpected RPC %s", method)
	})}
	key, err := rt.loadPage(ctx)
	if err != nil || key != "fixture-key" || rt.oPEP7c != "user@example.test" || rt.qrtxK != "12345" {
		t.Fatalf("WIZ: key=%q account=%q id=%q err=%v", key, rt.oPEP7c, rt.qrtxK, err)
	}
	headers := rt.State().Headers
	if headers.Get("oPEP7c") != rt.oPEP7c || headers.Get("QrtxK") != rt.qrtxK {
		t.Fatalf("missing WIZ account headers: %v", headers)
	}
	body, err := rt.pageRequest(ctx, key, "visit", pageRPC{"GetUserPreferences", "[]"})
	if err != nil || string(body) != `["ok"]` || strings.Join(calls, ",") != "GetUserPreferences,AcceptTerms,GetUserPreferences" {
		t.Fatalf("calls=%v body=%s err=%v", calls, body, err)
	}
}

func TestMergeSetCookieAntiClobberAndTripleAuth(t *testing.T) {
	now := time.Unix(1700000000, 0).UTC()
	state := fixtureSigningState()
	for _, cookie := range fixtureSigningState().Cookies {
		for _, value := range []string{"", "deleted", "NULL", "none", "undefined", "bad; Max-Age=-1", "bad; Max-Age=0", "bad; Expires=" + now.Format(http.TimeFormat)} {
			header := cookie.Name + "=" + value + "; Domain=.google.com; Path=/; Secure"
			if err := state.MergeSetCookieHeaders([]string{header}, aiStudioOrigin+"/", now); err != nil {
				t.Fatal(err)
			}
			if got, ok := state.CookieValue(cookie.Name, aiStudioOrigin+"/", now); !ok || got != cookie.Value || len(state.Cookies) != 3 {
				t.Fatalf("%s changed credential to %q", header, got)
			}
		}
	}
	check := func(state StorageState, values ...string) {
		t.Helper()
		var parts []string
		for i, label := range []string{"SAPISIDHASH", "SAPISID1PHASH", "SAPISID3PHASH"} {
			digest := sha1.Sum([]byte("1700000000 " + values[i] + " https://aistudio.google.com"))
			parts = append(parts, fmt.Sprintf("%s 1700000000_%x", label, digest))
		}
		if got, err := NewSigner().AuthorizationAt(state, now); err != nil || got != strings.Join(parts, " ") {
			t.Fatalf("triple auth=%q err=%v", got, err)
		}
	}
	check(state, "primary", "first", "third")
	state.Cookies[1].Name = "1PAPISID"
	state.Cookies[2].Name = "3PAPISID"
	check(state, "primary", "first", "third")
	state.Cookies = state.Cookies[1:2]
	check(state, "first", "first", "first")
}

func TestCurrentVM12HourIncrementalRenewal(t *testing.T) {
	if waaLifetime != 12*time.Hour {
		t.Fatalf("VM lifetime = %v", waaLifetime)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	const source = `globalThis.fixtureVM = {a(program, ready) { ready(done => done("snapshot-" + program)); }};`
	hash := waa.InterpreterHash([]byte(source))
	defer waaInterpreterCache.Delete(hash)
	defer waaInterpreterHashes.Delete(hash)
	rt := &goWAARuntime{storage: fixtureSigningState(), pageLoaded: time.Now()}
	rt.profile, rt.userAgent, rt.acceptLanguage = profileFromFingerprint(nil)
	rt.profile.PageURL = aiStudioOrigin + "/prompts/new_chat"
	rt.profile.Locale, rt.profile.TimeZone = "en-US", "UTC"
	defer rt.Close()
	calls := 0
	rt.client = &http.Client{Transport: fixtureTransport(func(req *http.Request) (*http.Response, error) {
		if req.URL.String() != waaCreateURL || req.Method != http.MethodPost {
			return nil, fmt.Errorf("unexpected download or RPC: %s", req.URL)
		}
		calls++
		defer req.Body.Close()
		var args []string
		if err := json.NewDecoder(req.Body).Decode(&args); err != nil {
			return nil, err
		}
		if len(args) != 3 || args[0] != waaRequestKey || args[1] != hash || args[2] != "snapshot-old" {
			return nil, fmt.Errorf("unexpected renewal arguments: %v", args)
		}
		return fixtureResponse(200, fmt.Sprintf(`[["id",null,null,%q,"new","fixtureVM",null,""]]`, hash)), nil
	})}
	old, err := rt.startVM(ctx, waa.Challenge{
		InterpreterJavaScript: source, InterpreterHash: hash, Program: "old", GlobalName: "fixtureVM",
	})
	if err != nil {
		t.Fatal(err)
	}
	rt.vm = old
	rt.vmExpires = time.Now().Add(-time.Second)
	before := time.Now()
	next, err := rt.currentVM(ctx, false)
	after := time.Now()
	if err != nil || next == nil || next == old || next != rt.vm || calls != 1 {
		t.Fatalf("renewal failed: calls=%d err=%v", calls, err)
	}
	if rt.vmExpires.Before(before.Add(waaLifetime)) || rt.vmExpires.After(after.Add(waaLifetime)) {
		t.Fatalf("unexpected renewal expiry: %v", rt.vmExpires)
	}
	if snapshot, err := next.RefreshSnapshot(ctx); err != nil || snapshot != "snapshot-new" {
		t.Fatalf("new VM snapshot=%q err=%v", snapshot, err)
	}
	if reused, err := rt.currentVM(ctx, false); err != nil || reused != next || calls != 1 {
		t.Fatalf("fresh VM was not reused: calls=%d err=%v", calls, err)
	}
}
