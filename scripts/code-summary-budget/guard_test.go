package codesummarize

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"github.com/nano-brain/nano-brain/internal/config"
	"github.com/rs/zerolog"
	"time"
)

const fixtureWorkspace = "023527c1b270fb771a056220af02a22759c9b998d25b0241f615883d7a8d23c2"
const fixtureRoot = "/Users/hoainho/Document/Personal/img2"

func fixtureEvidence(now time.Time) summaryEvidence {
	return summaryEvidence{Observed: now, ValidUntil: now.Add(10 * time.Second),
		Endpoint: summaryEndpoint, Model: summaryModel, Account: "synthetic-account",
		AccountBound: true, ExclusiveBound: true,
		Windows: []summaryWindow{
			{ID: "general:5h", Reset: now.Add(5 * time.Hour), Capacity: 100000, Remaining: 100000, Debit: 1},
			{ID: "general:7d", Reset: now.Add(7 * 24 * time.Hour), Capacity: 100000, Remaining: 100000, Debit: 1},
		}}
}

func boundFixtureEvidence(ctx context.Context, req *http.Request, now time.Time) summaryEvidence {
	e := fixtureEvidence(now)
	e.Credential = sha256.Sum256([]byte(req.Header.Get("Authorization")))
	e.Payload = ctx.Value(summaryScopeKey{}).(summaryScope).payload
	return e
}

type localSummaryTransport struct {
	url       *url.URL
	transport http.RoundTripper
}

func (f localSummaryTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	// Rewrite only after the real guard approved the canonical MiniMax route.
	// The fixture transport cannot address anything except its local HTTP server.
	local := req.Clone(req.Context())
	u := *req.URL
	u.Scheme, u.Host = f.url.Scheme, f.url.Host
	local.URL, local.Host = &u, f.url.Host
	return f.transport.RoundTrip(local)
}

func configureSummaryFixture(t *testing.T, p *LLMProvider, localURL, ledger string, now time.Time) *summaryGuard {
	t.Helper()
	target, err := url.Parse(localURL)
	if err != nil || target.Hostname() != "127.0.0.1" {
		t.Fatal("fixture transport must be loopback")
	}
	p.providerURL, p.model = strings.TrimSuffix(summaryEndpoint, "/chat/completions"), summaryModel
	p.apiKey = "synthetic-key"
	g := p.httpClient.Transport.(*summaryGuard)
	g.ledger, g.now = ledger, func() time.Time { return now }
	g.workspaces = func(context.Context) (map[string]string, error) { return summaryWorkspaces, nil }
	g.quota = func(ctx context.Context, req *http.Request) (summaryEvidence, error) {
		return boundFixtureEvidence(ctx, req, g.now()), nil
	}
	g.resolve = func(path string) (string, error) { return path, nil } // synthetic filesystem observation
	g.next = localSummaryTransport{target, &http.Transport{DisableKeepAlives: true}}
	return g
}

func fixtureContext() context.Context {
	return context.WithValue(context.Background(), summaryScopeKey{}, summaryScope{workspace: fixtureWorkspace})
}
func fixtureSymbols() []SymbolForSummary {
	return []SymbolForSummary{{Name: "Synthetic", File: fixtureRoot + "/synthetic.go", Code: "func Synthetic() {}"}}
}
func fixtureProvider(t *testing.T, handler http.HandlerFunc) (*LLMProvider, *summaryGuard) {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	p := NewLLMProvider(config.CodeSummarizationConfig{ProviderURL: strings.TrimSuffix(summaryEndpoint, "/chat/completions"), Model: summaryModel}, zerolog.Nop())
	return p, configureSummaryFixture(t, p, server.URL, filepath.Join(t.TempDir(), "attempts.sqlite"), time.Date(2026, 11, 24, 12, 0, 0, 0, time.UTC))
}
func fixtureOK(w http.ResponseWriter, r *http.Request) {
	io.Copy(io.Discard, r.Body)
	w.Header().Set("Content-Type", "application/json")
	io.WriteString(w, `{"choices":[{"message":{"content":"{\"summaries\":[]}"}}]}`)
}
func ledgerCount(t *testing.T, path string) int {
	t.Helper()
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var n int
	if err := db.QueryRow("SELECT COUNT(*) FROM summary_attempts_v1").Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}
func seedAttempts(t *testing.T, g *summaryGuard, n int) {
	t.Helper()
	if err := g.claim(context.Background(), fixtureEvidence(g.now())); err != nil {
		t.Fatal(err)
	}
	db, err := sql.Open("sqlite", g.ledger)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < ?) INSERT INTO summary_attempts_v1(day,claimed_ns) SELECT ?,? FROM n", n-1, g.now().UTC().Format("2006-01-02"), g.now().UnixNano())
	if err != nil {
		t.Fatal(err)
	}
}

func TestSendBudgetQuotaAndWorkspace(t *testing.T) {
	cases := []struct {
		name string
		edit func(*summaryEvidence)
		want bool
	}{
		{"allowed", func(*summaryEvidence) {}, true},
		{"missing", func(e *summaryEvidence) { *e = summaryEvidence{} }, false},
		{"unknown_debit", func(e *summaryEvidence) { e.Windows[0].Debit = 0 }, false},
		{"unbound_account", func(e *summaryEvidence) { e.AccountBound = false }, false},
		{"unbounded_concurrent_use", func(e *summaryEvidence) { e.ExclusiveBound = false }, false},
		{"expired", func(e *summaryEvidence) { e.ValidUntil = e.Observed }, false},
		{"wrong_credential", func(e *summaryEvidence) { e.Credential = [32]byte{} }, false},
		{"wrong_payload", func(e *summaryEvidence) { e.Payload = [32]byte{} }, false},
		{"stale", func(e *summaryEvidence) { e.Observed = e.Observed.Add(-16 * time.Second) }, false},
		{"future", func(e *summaryEvidence) { e.Observed = e.Observed.Add(time.Second) }, false},
		{"low", func(e *summaryEvidence) { e.Windows[0].Remaining = 30000 }, false},
		{"exact_threshold", func(e *summaryEvidence) { e.Windows[0].Remaining = 30001 }, true},
		{"near_threshold", func(e *summaryEvidence) { e.Windows[0].Remaining = 30000; e.Windows[0].Debit = 2 }, false},
		{"second_window_low", func(e *summaryEvidence) { e.Windows[1].Remaining = 30000 }, false},
		{"missing_window", func(e *summaryEvidence) { e.Windows = e.Windows[:1] }, false},
		{"video_not_text", func(e *summaryEvidence) { e.Windows[1].ID = "video:7d" }, false},
		{"duplicate_window", func(e *summaryEvidence) { e.Windows[1].ID = e.Windows[0].ID }, false},
		{"unknown_reset", func(e *summaryEvidence) { e.Windows[0].Reset = time.Time{} }, false},
		{"wrong_endpoint", func(e *summaryEvidence) { e.Endpoint = "https://example.invalid" }, false},
		{"wrong_model", func(e *summaryEvidence) { e.Model = "other" }, false},
	}
	for _, tt := range cases {
		t.Run(tt.name, func(t *testing.T) {
			var requests atomic.Int64
			p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
			g.quota = func(ctx context.Context, req *http.Request) (summaryEvidence, error) {
				e := boundFixtureEvidence(ctx, req, g.now())
				tt.edit(&e)
				return e, nil
			}
			_, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil)
			want := int64(0)
			if tt.want {
				want = 1
			}
			if (err == nil) != tt.want || requests.Load() != want {
				t.Fatalf("error=%v requests=%d want=%d", err, requests.Load(), want)
			}
		})
	}
	for _, name := range []string{"Personal", "name_only", "wrong_hash", "wrong_root", "foreign_source", "symlink", "fallback", "graph_source"} {
		t.Run(name, func(t *testing.T) {
			var requests atomic.Int64
			p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
			ctx := fixtureContext()
			symbols := fixtureSymbols()
			var graph map[string]*SymbolGraphContext
			switch name {
			case "Personal":
				ctx = context.WithValue(ctx, summaryScopeKey{}, summaryScope{workspace: "091ae88e9ebe5d413472e7b92ae366657e889550ae47b447f7b3140d365bb88c"})
			case "name_only":
				ctx = context.WithValue(ctx, summaryScopeKey{}, summaryScope{workspace: "img2"})
			case "wrong_hash":
				ctx = context.WithValue(ctx, summaryScopeKey{}, summaryScope{workspace: strings.Repeat("0", 64)})
			case "wrong_root":
				g.workspaces = func(context.Context) (map[string]string, error) {
					return map[string]string{fixtureWorkspace: "/tmp/img2"}, nil
				}
			case "foreign_source":
				symbols[0].File = "/Users/hoainho/Document/Personal/other/private.go"
			case "symlink":
				g.resolve = func(string) (string, error) { return "/tmp/other/private.go", nil }
			case "fallback":
				p.providerURL = "https://other.invalid/v1"
			case "graph_source":
				graph = map[string]*SymbolGraphContext{symbols[0].File + "::" + symbols[0].Name: {Callees: []string{"/other/private.go::secret"}}}
			}
			_, err := p.SummarizeBatch(ctx, symbols, graph)
			if err == nil || requests.Load() != 0 {
				t.Fatalf("refusal failed: %v requests=%d", err, requests.Load())
			}
		})
	}
}

func TestSendBudgetConcurrentLastSlotAndDay(t *testing.T) {
	var requests atomic.Int64
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
	seedAttempts(t, g, 1499)
	var wg sync.WaitGroup
	var allowed atomic.Int64
	for hash, root := range summaryWorkspaces {
		wg.Add(1)
		go func(hash, root string) {
			defer wg.Done()
			ctx := context.WithValue(context.Background(), summaryScopeKey{}, summaryScope{workspace: hash})
			symbols := fixtureSymbols()
			symbols[0].File = root + "/synthetic.go"
			if _, err := p.SummarizeBatch(ctx, symbols, nil); err == nil {
				allowed.Add(1)
			}
		}(hash, root)
	}
	wg.Wait()
	if requests.Load() != 1 || allowed.Load() != 1 || ledgerCount(t, g.ledger) != 1500 {
		t.Fatalf("allowed=%d requests=%d claims=%d", allowed.Load(), requests.Load(), ledgerCount(t, g.ledger))
	}
	// Distinct UTC day has a distinct 1500 ceiling, while quota reservations survive.
	tomorrow := g.now().Add(24 * time.Hour)
	g.now = func() time.Time { return tomorrow }
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err != nil {
		t.Fatal(err)
	}
	if requests.Load() != 2 || ledgerCount(t, g.ledger) != 1501 {
		t.Fatal("UTC day did not advance")
	}
}

func TestSendBudgetTimeoutRestartRetryRedirect(t *testing.T) {
	var requests atomic.Int64
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) {
		n := requests.Add(1)
		if n == 1 {
			time.Sleep(60 * time.Millisecond)
			return
		}
		if n == 2 {
			w.WriteHeader(503)
			return
		}
		if n == 3 {
			http.Redirect(w, r, "/must-not-resend", http.StatusTemporaryRedirect)
			return
		}
		fixtureOK(w, r)
	})
	p.httpClient.Timeout = 20 * time.Millisecond
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
		t.Fatal("expected timeout")
	}
	if ledgerCount(t, g.ledger) != 1 {
		t.Fatal("timeout refunded")
	}
	// New guard/client opens the persisted ledger, like a process restart.
	old := g
	p.httpClient.Timeout = time.Second
	restarted := newSummaryGuard()
	*restarted = *old
	p.httpClient.Transport = restarted
	for range 2 {
		if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
			t.Fatal("expected HTTP refusal")
		}
	}
	if requests.Load() != 3 || ledgerCount(t, g.ledger) != 3 {
		t.Fatalf("redirect or retry mismatch: requests=%d claims=%d", requests.Load(), ledgerCount(t, g.ledger))
	}
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err != nil {
		t.Fatal(err)
	}
	if requests.Load() != 4 || ledgerCount(t, g.ledger) != 4 {
		t.Fatal("retry must consume its own attempt")
	}
}

func TestSendBudgetReservationsAndBrokenLedger(t *testing.T) {
	for _, kind := range []string{"reserved_last_unit", "corrupt", "unavailable", "clock_rollback"} {
		t.Run(kind, func(t *testing.T) {
			var requests atomic.Int64
			p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
			switch kind {
			case "reserved_last_unit":
				g.quota = func(ctx context.Context, req *http.Request) (summaryEvidence, error) {
					e := boundFixtureEvidence(ctx, req, g.now())
					e.Windows[0].Remaining = 30001
					return e, nil
				}
				if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err != nil {
					t.Fatal(err)
				}
			case "corrupt":
				if err := os.WriteFile(g.ledger, []byte("corrupt sqlite"), 0600); err != nil {
					t.Fatal(err)
				}
			case "unavailable":
				g.ledger = filepath.Join(t.TempDir(), "missing", "db.sqlite")
			case "clock_rollback":
				if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err != nil {
					t.Fatal(err)
				}
				past := g.now().Add(-time.Second)
				g.now = func() time.Time { return past }
			}
			before := requests.Load()
			if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
				t.Fatal("expected fail closed")
			}
			if requests.Load() != before {
				t.Fatal("unexpected network send")
			}
		})
	}
}

// Same executable, separate OS processes, shared isolated SQLite DB. The real
// provider path is used; only external quota/workspace/filesystem/HTTP are fixtures.
func TestSendBudgetProcessHelper(t *testing.T) {
	if os.Getenv("SUMMARY_FIXTURE_CHILD") != "1" {
		return
	}
	p := NewLLMProvider(config.CodeSummarizationConfig{}, zerolog.Nop())
	g := configureSummaryFixture(t, p, os.Getenv("SUMMARY_FIXTURE_URL"), os.Getenv("SUMMARY_FIXTURE_DB"), time.Date(2026, 11, 24, 12, 0, 0, 0, time.UTC))
	_, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil)
	if err != nil && !strings.Contains(err.Error(), "daily attempt ceiling") {
		t.Fatal(err)
	}
	if err == nil && ledgerCount(t, g.ledger) != 1500 {
		t.Fatal("send preceded commit")
	}
}
func TestSendBudgetMultipleProcesses(t *testing.T) {
	var requests atomic.Int64
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) }))
	defer server.Close()
	p := NewLLMProvider(config.CodeSummarizationConfig{}, zerolog.Nop())
	g := configureSummaryFixture(t, p, server.URL, filepath.Join(t.TempDir(), "db.sqlite"), time.Date(2026, 11, 24, 12, 0, 0, 0, time.UTC))
	seedAttempts(t, g, 1499)
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	cmds := make([]*exec.Cmd, 6)
	for i := range cmds {
		cmds[i] = exec.Command(executable, "-test.run=^TestSendBudgetProcessHelper$")
		cmds[i].Env = append(os.Environ(), "SUMMARY_FIXTURE_CHILD=1", "SUMMARY_FIXTURE_URL="+server.URL, "SUMMARY_FIXTURE_DB="+g.ledger)
		if err := cmds[i].Start(); err != nil {
			t.Fatal(err)
		}
	}
	for _, cmd := range cmds {
		if err := cmd.Wait(); err != nil {
			t.Fatalf("child exit: %v", err)
		}
	}
	if requests.Load() != 1 || ledgerCount(t, g.ledger) != 1500 {
		t.Fatalf("process race: requests=%d claims=%d", requests.Load(), ledgerCount(t, g.ledger))
	}
	t.Logf("separate_processes=6 provider_requests=%d durable_attempts=%d", requests.Load(), ledgerCount(t, g.ledger))
}

func TestSendBudgetProcessCrashConsumed(t *testing.T) {
	var requests atomic.Int64
	received, release := make(chan struct{}), make(chan struct{})
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) {
		if requests.Add(1) == 1 {
			close(received)
			<-release
		}
		fixtureOK(w, r)
	})
	target := g.next.(localSummaryTransport).url.String()
	seedAttempts(t, g, 1498)
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	child := exec.Command(executable, "-test.run=^TestSendBudgetProcessHelper$")
	child.Env = append(os.Environ(), "SUMMARY_FIXTURE_CHILD=1", "SUMMARY_FIXTURE_URL="+target, "SUMMARY_FIXTURE_DB="+g.ledger)
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	defer close(release)
	select {
	case <-received:
	case <-time.After(10 * time.Second):
		child.Process.Kill()
		child.Wait()
		t.Fatal("child never reached local provider")
	}
	if err := child.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	if err := child.Wait(); err == nil {
		t.Fatal("child unexpectedly completed")
	}
	if ledgerCount(t, g.ledger) != 1499 {
		t.Fatal("crashed send refunded")
	}
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err != nil {
		t.Fatal(err)
	}
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
		t.Fatal("restart exceeded last slot")
	}
	if requests.Load() != 2 || ledgerCount(t, g.ledger) != 1500 {
		t.Fatalf("requests=%d claims=%d", requests.Load(), ledgerCount(t, g.ledger))
	}
	t.Logf("killed_after_receipt=true restarted_provider_requests=%d durable_attempts=%d", requests.Load(), ledgerCount(t, g.ledger))
}

func TestSendBudgetInstalledPercentMeterCannotAuthorize(t *testing.T) {
	var requests atomic.Int64
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
	dir := t.TempDir()
	// Exact installed observation shape; no invented bound or reservation fields.
	script := `#!/bin/sh
printf '%s' '{"reports":[{"provider":"minimax-code","fetchedAt":1795521600000,"limits":[{"id":"general:5h","window":{"resetsAt":1795539600000},"amount":{"remaining":99,"unit":"percent"}},{"id":"general:7d","window":{"resetsAt":1796126400000},"amount":{"remaining":99,"unit":"percent"}}]}]}'
`
	if err := os.WriteFile(filepath.Join(dir, "omp"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir)
	g.quota = readSummaryQuota
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
		t.Fatal("percent-only meter authorized send")
	}
	if requests.Load() != 0 {
		t.Fatal("percent observation escaped as authority")
	}
}

func TestSendBudgetConcurrentQuotaReservation(t *testing.T) {
	var requests atomic.Int64
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
	g.quota = func(ctx context.Context, req *http.Request) (summaryEvidence, error) {
		e := boundFixtureEvidence(ctx, req, g.now())
		e.Windows[0].Remaining = 30001
		return e, nil
	}
	var wg sync.WaitGroup
	var allowed atomic.Int64
	for range 6 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
				allowed.Add(1)
			}
		}()
	}
	wg.Wait()
	if allowed.Load() != 1 || requests.Load() != 1 || ledgerCount(t, g.ledger) != 1 {
		t.Fatalf("allowed=%d provider_requests=%d reservations=%d", allowed.Load(), requests.Load(), ledgerCount(t, g.ledger))
	}
}

func TestSendBudgetRedirectNeverResends(t *testing.T) {
	for _, status := range []int{301, 302, 303, 307, 308} {
		t.Run(http.StatusText(status), func(t *testing.T) {
			var requests atomic.Int64
			p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) {
				requests.Add(1)
				w.Header().Set("Location", "/resend-forbidden")
				w.WriteHeader(status)
			})
			if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil {
				t.Fatal("expected redirect refusal")
			}
			if requests.Load() != 1 || ledgerCount(t, g.ledger) != 1 {
				t.Fatalf("redirect requests=%d claims=%d", requests.Load(), ledgerCount(t, g.ledger))
			}
		})
	}
}
