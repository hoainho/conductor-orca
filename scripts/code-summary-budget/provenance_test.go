package codesummarize

import (
	"database/sql"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// M2, M5 and M9 exercise independent boundaries; no runtime behavior change.

func TestSendBudgetSiblingPrefix(t *testing.T) {
	for _, tt := range []struct {
		name, path string
		allowed    bool
	}{
		{"in_root", fixtureRoot + "/synthetic.go", true},
		{"sibling_prefix", "/Users/hoainho/Document/Personal/img2interior/synthetic.go", false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			var requests atomic.Int64
			p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
			symbols := fixtureSymbols()
			symbols[0].File = tt.path
			_, err := p.SummarizeBatch(fixtureContext(), symbols, nil)
			want := int64(0)
			if tt.allowed {
				want = 1
			}
			if (err == nil) != tt.allowed || requests.Load() != want {
				t.Fatalf("error=%v provider_requests=%d want=%d", err, requests.Load(), want)
			}
			if tt.allowed && ledgerCount(t, g.ledger) != 1 {
				t.Fatal("allowed sibling control did not claim")
			}
		})
	}
}

func TestSendBudgetUTCMidnight(t *testing.T) {
	var requests atomic.Int64
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
	zone := time.FixedZone("UTC-8", -8*3600)
	end := time.Date(2026, 11, 24, 23, 59, 59, 999999999, time.UTC)
	g.now = func() time.Time { return end.In(zone) }
	seedAttempts(t, g, 1500)
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err == nil || !strings.Contains(err.Error(), "daily attempt ceiling") {
		t.Fatalf("last UTC nanosecond: %v", err)
	}
	if requests.Load() != 0 || ledgerCount(t, g.ledger) != 1500 {
		t.Fatal("exhausted day sent or claimed")
	}
	next := end.Add(time.Nanosecond)
	if end.In(zone).Day() != next.In(zone).Day() {
		t.Fatal("fixture must retain its non-UTC calendar date")
	}
	g.now = func() time.Time { return next.In(zone) }
	if _, err := p.SummarizeBatch(fixtureContext(), fixtureSymbols(), nil); err != nil {
		t.Fatalf("UTC midnight must renew the ceiling: %v", err)
	}
	db, err := sql.Open("sqlite", g.ledger)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var claims int
	if err := db.QueryRow("SELECT COUNT(*) FROM summary_attempts_v1 WHERE day='2026-11-25'").Scan(&claims); err != nil {
		t.Fatal(err)
	}
	if requests.Load() != 1 || claims != 1 || ledgerCount(t, g.ledger) != 1501 {
		t.Fatalf("provider_requests=%d new_UTC_day_claims=%d total=%d", requests.Load(), claims, ledgerCount(t, g.ledger))
	}
	t.Logf("non_UTC_clock=%s UTC_midnight_provider_requests=%d new_day_claims=%d total=%d", zone, requests.Load(), claims, ledgerCount(t, g.ledger))
}

func TestSendBudgetQualifiedCaller(t *testing.T) {
	for _, tt := range []struct {
		name, caller string
		allowed      bool
	}{
		{"in_root_caller", fixtureRoot + "/caller.go::Caller", true},
		{"foreign_caller", "/Users/hoainho/Document/Personal/img2interior/caller.go::Caller", false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			var requests atomic.Int64
			p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) { requests.Add(1); fixtureOK(w, r) })
			symbols := fixtureSymbols()
			// The callee is deliberately bare: it must not mask a skipped caller check.
			graph := map[string]*SymbolGraphContext{symbols[0].File + "::" + symbols[0].Name: {Callers: []CallerInfo{{Name: tt.caller, Frequency: 1}}, Callees: []string{"Dependency"}}}
			_, err := p.SummarizeBatch(fixtureContext(), symbols, graph)
			want := int64(0)
			if tt.allowed {
				want = 1
			}
			if (err == nil) != tt.allowed || requests.Load() != want {
				t.Fatalf("qualified caller: error=%v provider_requests=%d want=%d", err, requests.Load(), want)
			}
			if tt.allowed && ledgerCount(t, g.ledger) != 1 {
				t.Fatal("allowed caller control did not claim")
			}
		})
	}
}
