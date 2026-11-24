//go:build summaryfixture

package codesummarize

import (
	"context"
	"database/sql"
	"encoding/json"
	"net/http"
	"os"
	"strings"
	"sync/atomic"
	"testing"

	_ "github.com/jackc/pgx/v5/stdlib"
	"github.com/nano-brain/nano-brain/internal/config"
	"github.com/nano-brain/nano-brain/internal/storage/sqlc"
	"github.com/nano-brain/nano-brain/migrations"
	"github.com/pressly/goose/v3"
	"github.com/rs/zerolog"
)

// Explicit opt-in: never use an inherited application/test DSN or live schema.
func TestSendBudgetNativeRuntime(t *testing.T) {
	dsn := os.Getenv("SUMMARY_DISPOSABLE_DSN")
	if dsn == "" {
		t.Fatal("requires newly-created disposable PostgreSQL container")
	}
	if !strings.Contains(dsn, "127.0.0.1:") || !strings.Contains(dsn, "/nanobrain_summary_fixture?") {
		t.Fatal("refusing non-disposable database")
	}
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	ctx := context.Background()
	var tables int
	if err := db.QueryRowContext(ctx, "SELECT COUNT(*) FROM pg_tables WHERE schemaname='public'").Scan(&tables); err != nil {
		t.Fatal(err)
	}
	if tables != 0 {
		t.Fatal("refusing non-empty database")
	}
	goose.SetBaseFS(migrations.FS)
	if err := goose.SetDialect("postgres"); err != nil {
		t.Fatal(err)
	}
	if err := goose.UpContext(ctx, db, "."); err != nil {
		t.Fatal(err)
	}
	q := sqlc.New(db)
	if _, err := q.UpsertWorkspace(ctx, sqlc.UpsertWorkspaceParams{Hash: fixtureWorkspace, Name: "synthetic", Path: fixtureRoot}); err != nil {
		t.Fatal(err)
	}
	symbol := fixtureSymbols()[0]
	doc, err := q.UpsertDocument(ctx, sqlc.UpsertDocumentParams{WorkspaceHash: fixtureWorkspace, ContentHash: "synthetic-doc", Title: "Synthetic", Content: symbol.Code, SourcePath: symbol.File, Collection: "code"})
	if err != nil {
		t.Fatal(err)
	}
	_, err = q.UpsertChunk(ctx, sqlc.UpsertChunkParams{DocumentID: doc.ID, WorkspaceHash: fixtureWorkspace, ContentHash: "synthetic-symbol", Content: symbol.Code, SymbolName: sql.NullString{String: symbol.Name, Valid: true}, SymbolKind: sql.NullString{String: "function", Valid: true}, ChunkType: "symbol", EmbeddingStrategy: "default"})
	if err != nil {
		t.Fatal(err)
	}
	var requests atomic.Int64
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) {
		n := requests.Add(1)
		if n == 1 {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		content := `{"summaries":[{"name":"Synthetic","file":"` + symbol.File + `","summary":"Synthetic local fixture."}]}`
		json.NewEncoder(w).Encode(map[string]any{"choices": []any{map[string]any{"message": map[string]any{"content": content}}}})
	})
	cfg := config.CodeSummarizationConfig{BatchSize: 1, MaxSummariesPerCycle: 1, MaxRetries: 2, RetryBackoffSeconds: 1, Model: summaryModel}
	svc := NewService(cfg, p, NewBudgetTracker(q), q, nil, zerolog.Nop()).WithWorkspaceLister(q)
	processed, _, failures, err := svc.RunOnce(ctx, fixtureWorkspace)
	if err != nil || processed != 1 || failures != 0 {
		t.Fatalf("RunOnce processed=%d failures=%d error=%v", processed, failures, err)
	}
	var summaries int
	if err := db.QueryRow("SELECT COUNT(*) FROM documents WHERE tags @> ARRAY['symbol-summary']::text[]").Scan(&summaries); err != nil {
		t.Fatal(err)
	}
	if requests.Load() != 2 || ledgerCount(t, g.ledger) != 2 || summaries != 1 {
		t.Fatalf("requests=%d attempts=%d summaries=%d", requests.Load(), ledgerCount(t, g.ledger), summaries)
	}
	if err := q.UpsertGraphEdge(ctx, sqlc.UpsertGraphEdgeParams{WorkspaceHash: fixtureWorkspace, SourceNode: symbol.File + "::" + symbol.Name, TargetNode: symbol.File + "::Dependency", EdgeType: "calls", SourceFile: symbol.File, Metadata: json.RawMessage(`{}`)}); err != nil {
		t.Fatal(err)
	}
	graphProcessed, graphErrors := 0, 0
	svc.processGraphContextStale(ctx, fixtureWorkspace, &graphProcessed, &graphErrors)
	if graphProcessed != 1 || graphErrors != 0 || requests.Load() != 3 || ledgerCount(t, g.ledger) != 3 {
		t.Fatalf("graph path: processed=%d errors=%d requests=%d attempts=%d", graphProcessed, graphErrors, requests.Load(), ledgerCount(t, g.ledger))
	}
	g.quota = func(context.Context, *http.Request) (summaryEvidence, error) { return summaryEvidence{}, nil }
	deniedProcessed, deniedErrors := svc.splitAndSend(ctx, fixtureWorkspace, fixtureSymbols(), nil)
	if deniedProcessed != 0 || deniedErrors != 1 || requests.Load() != 3 || ledgerCount(t, g.ledger) != 3 {
		t.Fatal("denied quota reached provider")
	}
	// Denied summary work leaves ordinary document/query processing available.
	if _, err := q.UpsertDocument(ctx, sqlc.UpsertDocumentParams{WorkspaceHash: fixtureWorkspace, ContentHash: "ordinary-doc", Title: "Ordinary", Content: "No summarization", SourcePath: symbol.File + ".md", Collection: "code"}); err != nil {
		t.Fatal(err)
	}
	t.Logf("native_runtime=RunOnce->splitAndSend->sendWithRetry->SummarizeBatch->guard->SQLite_COMMIT->local_HTTP provider_requests=%d durable_attempts=%d stored_summaries=%d graph_processed=%d denied_errors=%d ordinary_write=ok", requests.Load(), ledgerCount(t, g.ledger), summaries, graphProcessed, deniedErrors)
}
