package codesummarize

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"database/sql"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	_ "modernc.org/sqlite"
)

const summaryEndpoint = "https://api.minimax.io/v1/chat/completions"
const summaryModel = "MiniMax-M3.1-Flash"
const summaryLedger = "/Users/hoainho/.nano-brain/code-summary-attempts.sqlite"
const summaryLimit = 1500

type summaryScopeKey struct{}
type summaryScope struct {
	workspace string
	paths     []string
	payload   [32]byte
}
type summaryWindow struct {
	ID                         string
	Reset                      time.Time
	Capacity, Remaining, Debit int64
}
type summaryEvidence struct {
	Observed, ValidUntil         time.Time
	Endpoint, Model, Account     string
	AccountBound, ExclusiveBound bool
	Credential, Payload          [32]byte
	Windows                      []summaryWindow
}
type summaryGuard struct {
	ledger     string
	now        func() time.Time
	workspaces func(context.Context) (map[string]string, error)
	quota      func(context.Context, *http.Request) (summaryEvidence, error)
	resolve    func(string) (string, error)
	next       http.RoundTripper
}

// Exact hash/path pairs observed via the read-only local workspace API.
// These are local downstream policy, not a reusable upstream allow-list.
var summaryWorkspaces = map[string]string{
	"023527c1b270fb771a056220af02a22759c9b998d25b0241f615883d7a8d23c2": "/Users/hoainho/Document/Personal/img2",
	"3234275621f18c33b93fac033957276145d44accda4495104c359a98a93bc8d6": "/Users/hoainho/Document/Personal/img2interior",
	"6dc6c73250239f3682065416a5650b802678ea9d61131bf433110bed540c316e": "/Users/hoainho/Document/Personal/img2threejs",
	"1c53c2b66cbe8ea7c92a4f5f227219488bf2eaf61c802e886daecf9cd2824f94": "/Users/hoainho/Document/Personal/img2threejs-character",
	"cd573d04515b0e8d8d4658763e1d6d9178d5a19bead70c6297e8d322bb8983be": "/Users/hoainho/Document/Personal/img2threejs-showcase",
	"8abb2e6c3a83e9fa182cc327ee5436d29f4413c8cccab3a70a8b9ca1b3201835": "/Users/hoainho/Document/Personal/wild-crown",
}

func newSummaryGuard() *summaryGuard {
	// No proxy, connection reuse, HTTP/2 replay, custom idempotency, or redirect.
	// Non-replayable POST bodies are also set at the caller.
	transport := &http.Transport{DisableKeepAlives: true, ForceAttemptHTTP2: false,
		TLSNextProto: map[string]func(string, *tls.Conn) http.RoundTripper{}}
	return &summaryGuard{ledger: summaryLedger, now: time.Now, resolve: filepath.EvalSymlinks,
		workspaces: readSummaryWorkspaces, quota: readSummaryQuota, next: transport}
}

func readSummaryWorkspaces(ctx context.Context) (map[string]string, error) {
	client := &http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{Proxy: nil, DisableKeepAlives: true},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://localhost:3101/api/v1/workspaces", nil)
	if err != nil {
		return nil, err
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("summary workspace identity unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("summary workspace identity refused")
	}
	var data struct {
		Workspaces []struct {
			Hash string `json:"hash"`
			Root string `json:"root_path"`
		} `json:"workspaces"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&data); err != nil {
		return nil, fmt.Errorf("summary workspace identity invalid")
	}
	result := make(map[string]string, len(data.Workspaces))
	for _, ws := range data.Workspaces {
		if _, exists := result[ws.Hash]; exists {
			return nil, fmt.Errorf("summary workspace identity ambiguous")
		}
		result[ws.Hash] = ws.Root
	}
	return result, nil
}

// The installed meter reports percent observations, not per-attempt cost bounds
// or reservations, and its credential ID is not an attestation for our API key.
// Parse the real observation; leave unsupported guarantees explicitly absent.
// No environment variable, key-presence check, or config can assert those facts.
func readSummaryQuota(ctx context.Context, _ *http.Request) (summaryEvidence, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	data, err := exec.CommandContext(ctx, "omp", "usage", "--provider", "minimax-code", "--json").Output()
	if err != nil {
		return summaryEvidence{}, fmt.Errorf("summary quota observation unavailable")
	}
	var meter struct {
		Reports []struct {
			Provider  string `json:"provider"`
			FetchedAt int64  `json:"fetchedAt"`
			Limits    []struct {
				ID     string `json:"id"`
				Window struct {
					ResetsAt int64 `json:"resetsAt"`
				} `json:"window"`
				Amount struct {
					Remaining int64  `json:"remaining"`
					Unit      string `json:"unit"`
				} `json:"amount"`
			} `json:"limits"`
		} `json:"reports"`
	}
	if json.Unmarshal(data, &meter) != nil || len(meter.Reports) != 1 || meter.Reports[0].Provider != "minimax-code" {
		return summaryEvidence{}, fmt.Errorf("summary quota account ambiguous")
	}
	report := meter.Reports[0]
	e := summaryEvidence{Observed: time.UnixMilli(report.FetchedAt), Endpoint: summaryEndpoint, Model: summaryModel}
	for _, limit := range report.Limits {
		if limit.ID != "general:5h" && limit.ID != "general:7d" {
			continue
		}
		if limit.Amount.Unit != "percent" {
			return summaryEvidence{}, fmt.Errorf("summary quota units unknown")
		}
		e.Windows = append(e.Windows, summaryWindow{ID: limit.ID, Reset: time.UnixMilli(limit.Window.ResetsAt), Capacity: 100, Remaining: limit.Amount.Remaining})
	}
	return e, nil
}

func (g *summaryGuard) RoundTrip(req *http.Request) (*http.Response, error) {
	scope, ok := req.Context().Value(summaryScopeKey{}).(summaryScope)
	if !ok || req.Method != http.MethodPost || req.URL.String() != summaryEndpoint ||
		req.Host != "" && req.Host != req.URL.Host || req.Header.Get("Idempotency-Key") != "" ||
		req.Header.Get("X-Idempotency-Key") != "" || req.GetBody != nil {
		return nil, fmt.Errorf("summary send refused: unbound route or workspace")
	}
	root, ok := summaryWorkspaces[scope.workspace]
	if !ok || len(scope.paths) == 0 {
		return nil, fmt.Errorf("summary send refused: workspace forbidden")
	}
	live, err := g.workspaces(req.Context())
	if err != nil {
		return nil, err
	}
	if live[scope.workspace] != root {
		return nil, fmt.Errorf("summary send refused: workspace identity mismatch")
	}
	for _, source := range scope.paths {
		// source_path may include nano-brain symbol selectors; they are not filenames.
		path := strings.SplitN(source, "?", 2)[0]
		if !filepath.IsAbs(path) || filepath.Clean(path) != path || !strings.HasPrefix(path, root+"/") {
			return nil, fmt.Errorf("summary send refused: source outside workspace")
		}
		resolved, err := g.resolve(path)
		if err != nil || resolved != path {
			return nil, fmt.Errorf("summary send refused: source canonical identity unknown")
		}
	}
	evidence, err := g.quota(req.Context(), req)
	if err != nil {
		return nil, err
	}
	if req.Header.Get("Authorization") == "" || evidence.Credential != sha256.Sum256([]byte(req.Header.Get("Authorization"))) || evidence.Payload != scope.payload {
		return nil, fmt.Errorf("summary quota refused: observation not bound to this credential and payload")
	}
	if err := g.claim(req.Context(), evidence); err != nil {
		return nil, err
	}
	// Claim is committed durably before the first transport byte. Never refund:
	// HTTP errors, cancellation, ambiguous network outcome and crashes consume it.
	return g.next.RoundTrip(req)
}

func validateSummaryEvidence(e summaryEvidence, now time.Time) error {
	if e.Endpoint != summaryEndpoint || e.Model != summaryModel || e.Account == "" || !e.AccountBound || !e.ExclusiveBound {
		return fmt.Errorf("summary quota refused: no authoritative account-bound debit and concurrent-use guarantee")
	}
	if e.Observed.After(now) || now.Sub(e.Observed) > 15*time.Second || !e.ValidUntil.After(now) {
		return fmt.Errorf("summary quota refused: missing or stale evidence")
	}
	if len(e.Windows) != 2 {
		return fmt.Errorf("summary quota refused: both text windows required")
	}
	seen := map[string]bool{}
	for _, w := range e.Windows {
		if (w.ID != "general:5h" && w.ID != "general:7d") || seen[w.ID] || !w.Reset.After(now) ||
			w.Capacity <= 0 || w.Capacity > 1<<50 || w.Remaining < 0 || w.Remaining > w.Capacity || w.Debit <= 0 || w.Debit > w.Capacity {
			return fmt.Errorf("summary quota refused: unknown window, reset or debit semantics")
		}
		seen[w.ID] = true
	}
	return nil
}

// A separate SQLite ledger avoids touching any application schema or live DB.
// One fixed absolute production filename shares claims across all six identities,
// processes and restarts. Existing per-workspace success budgets remain in force.
func (g *summaryGuard) claim(ctx context.Context, evidence summaryEvidence) error {
	db, err := sql.Open("sqlite", g.ledger)
	if err != nil {
		return fmt.Errorf("summary ledger unavailable")
	}
	defer db.Close()
	db.SetMaxOpenConns(1)
	conn, err := db.Conn(ctx)
	if err != nil {
		return fmt.Errorf("summary ledger unavailable")
	}
	defer conn.Close()
	for _, statement := range []string{
		"PRAGMA busy_timeout=5000", "PRAGMA synchronous=FULL",
		"CREATE TABLE IF NOT EXISTS summary_attempts_v1 (id INTEGER PRIMARY KEY, day TEXT NOT NULL, claimed_ns INTEGER NOT NULL)",
		"CREATE TABLE IF NOT EXISTS summary_reservations_v1 (attempt INTEGER NOT NULL, account TEXT NOT NULL, window TEXT NOT NULL, reset_ms INTEGER NOT NULL, debit INTEGER NOT NULL CHECK(debit > 0), FOREIGN KEY(attempt) REFERENCES summary_attempts_v1(id))",
	} {
		if _, err := conn.ExecContext(ctx, statement); err != nil {
			return fmt.Errorf("summary ledger initialization refused")
		}
	}
	if _, err := conn.ExecContext(ctx, "BEGIN IMMEDIATE"); err != nil {
		return fmt.Errorf("summary ledger lock refused")
	}
	defer conn.ExecContext(context.Background(), "ROLLBACK")
	now := g.now().UTC() // Day is [00:00:00, next 00:00:00) UTC.
	if err := validateSummaryEvidence(evidence, now); err != nil {
		return err
	}
	var last int64
	if err := conn.QueryRowContext(ctx, "SELECT COALESCE(MAX(claimed_ns),0) FROM summary_attempts_v1").Scan(&last); err != nil {
		return fmt.Errorf("summary ledger invalid")
	}
	if now.UnixNano() < last {
		return fmt.Errorf("summary ledger refused: clock moved backwards")
	}
	day := now.Format("2006-01-02")
	var attempts int
	if err := conn.QueryRowContext(ctx, "SELECT COUNT(*) FROM summary_attempts_v1 WHERE day=?", day).Scan(&attempts); err != nil {
		return fmt.Errorf("summary ledger invalid")
	}
	if attempts >= summaryLimit {
		return fmt.Errorf("summary daily attempt ceiling reached")
	}
	for _, window := range evidence.Windows {
		var reserved int64
		// Never subtract local claims from a newer snapshot: retaining all debits for
		// the same reset epoch double-counts safely when provider accounting catches up.
		if err := conn.QueryRowContext(ctx, "SELECT COALESCE(SUM(debit),0) FROM summary_reservations_v1 WHERE account=? AND window=? AND reset_ms=?", evidence.Account, window.ID, window.Reset.UnixMilli()).Scan(&reserved); err != nil {
			return fmt.Errorf("summary reservations invalid")
		}
		if reserved > window.Remaining || (window.Remaining-reserved-window.Debit)*10 < window.Capacity*3 {
			return fmt.Errorf("summary quota refused: planned debit breaches 30 percent reserve")
		}
	}
	result, err := conn.ExecContext(ctx, "INSERT INTO summary_attempts_v1(day,claimed_ns) VALUES (?,?)", day, now.UnixNano())
	if err != nil {
		return fmt.Errorf("summary ledger claim failed")
	}
	id, err := result.LastInsertId()
	if err != nil {
		return fmt.Errorf("summary ledger claim failed")
	}
	for _, window := range evidence.Windows {
		if _, err := conn.ExecContext(ctx, "INSERT INTO summary_reservations_v1(attempt,account,window,reset_ms,debit) VALUES (?,?,?,?,?)", id, evidence.Account, window.ID, window.Reset.UnixMilli(), window.Debit); err != nil {
			return fmt.Errorf("summary reservation failed")
		}
	}
	if _, err := conn.ExecContext(ctx, "COMMIT"); err != nil {
		return fmt.Errorf("summary ledger commit uncertain; no send")
	}
	return nil
}
