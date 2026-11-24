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
	"github.com/nano-brain/nano-brain/internal/graph"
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
	if err := q.UpsertGraphEdge(ctx, sqlc.UpsertGraphEdgeParams{WorkspaceHash: fixtureWorkspace, SourceNode: symbol.File + "::" + symbol.Name, TargetNode: "Dependency", EdgeType: "calls", SourceFile: symbol.File, Metadata: json.RawMessage(`{}`)}); err != nil {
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
	t.Run("bare_graph_workspace_isolation", func(t *testing.T) { exerciseBareGraphWorkspaceIsolation(t, db, q) })
}

func exerciseBareGraphWorkspaceIsolation(t *testing.T, db *sql.DB, q *sqlc.Queries) {
	ctx := context.Background()
	cases := []struct{ hash, root, dependency string }{
		{fixtureWorkspace, fixtureRoot, "AlphaDependency"},
		{"3234275621f18c33b93fac033957276145d44accda4495104c359a98a93bc8d6", "/Users/hoainho/Document/Personal/img2interior", "BetaDependency"},
	}
	extractor, err := graph.NewGoGraphExtractor()
	if err != nil {
		t.Fatal(err)
	}
	persistCalls := func(hash, file, dependency string) {
		t.Helper()
		edges, err := extractor.ExtractEdges(file, []byte("package fixture\nfunc Shared() { "+dependency+"() }\n"))
		if err != nil {
			t.Fatal(err)
		}
		calls := 0
		for _, edge := range edges {
			if edge.Kind != graph.EdgeCalls {
				continue
			}
			if edge.SourceNode != file+"::Shared" || edge.TargetNode != dependency || strings.Contains(edge.TargetNode, "::") {
				t.Fatalf("unexpected extractor call edge: %+v", edge)
			}
			if err := q.UpsertGraphEdge(ctx, sqlc.UpsertGraphEdgeParams{WorkspaceHash: hash, SourceNode: edge.SourceNode, TargetNode: edge.TargetNode, EdgeType: "calls", SourceFile: edge.SourceFile, Metadata: json.RawMessage(`{}`)}); err != nil {
				t.Fatal(err)
			}
			calls++
		}
		if calls != 1 {
			t.Fatalf("extractor calls=%d want=1", calls)
		}
	}
	for _, tt := range cases {
		if _, err := q.UpsertWorkspace(ctx, sqlc.UpsertWorkspaceParams{Hash: tt.hash, Name: "fixture", Path: tt.root}); err != nil {
			t.Fatal(err)
		}
		code := "func Shared() { " + tt.dependency + "() }"
		file := tt.root + "/shared.go"
		doc, err := q.UpsertDocument(ctx, sqlc.UpsertDocumentParams{WorkspaceHash: tt.hash, ContentHash: tt.dependency + "-doc", Title: "Shared", Content: code, SourcePath: file, Collection: "code"})
		if err != nil {
			t.Fatal(err)
		}
		if _, err := q.UpsertChunk(ctx, sqlc.UpsertChunkParams{DocumentID: doc.ID, WorkspaceHash: tt.hash, ContentHash: tt.dependency + "-symbol", Content: code, SymbolName: sql.NullString{String: "Shared", Valid: true}, SymbolKind: sql.NullString{String: "function", Valid: true}, ChunkType: "symbol", EmbeddingStrategy: "default"}); err != nil {
			t.Fatal(err)
		}
		persistCalls(tt.hash, file, tt.dependency)
	}
	// An identical source node in a foreign workspace proves the SQL hash fence,
	// independently of different root strings or the shared symbol name.
	persistCalls(cases[1].hash, cases[0].root+"/shared.go", "ForeignWorkspaceOnly")
	for _, tt := range cases {
		node := tt.root + "/shared.go::Shared"
		contexts, err := FetchGraphContext(ctx, q, tt.hash, []string{node})
		if err != nil {
			t.Fatal(err)
		}
		gc := contexts[node]
		if gc == nil || len(gc.Callees) != 1 || gc.Callees[0] != tt.dependency || len(gc.Callers) != 0 {
			t.Fatalf("workspace query returned wrong bare graph: hash=%s graph=%+v", tt.hash, gc)
		}
	}
	var requests atomic.Int64
	observed := make(chan string, 8)
	p, g := fixtureProvider(t, func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		var request chatRequest
		if err := json.NewDecoder(r.Body).Decode(&request); err != nil || len(request.Messages) != 2 {
			t.Error("invalid outbound fixture request")
			w.WriteHeader(400)
			return
		}
		prompt := request.Messages[1].Content
		observed <- prompt
		file := cases[0].root + "/shared.go"
		if strings.Contains(prompt, cases[1].root+"/shared.go") {
			file = cases[1].root + "/shared.go"
		}
		content := `{"summaries":[{"name":"Shared","file":"` + file + `","summary":"Synthetic workspace-local summary."}]}`
		json.NewEncoder(w).Encode(map[string]any{"choices": []any{map[string]any{"message": map[string]any{"content": content}}}})
	})
	cfg := config.CodeSummarizationConfig{BatchSize: 1, MaxSummariesPerCycle: 1, MaxRetries: 1, Model: summaryModel}
	svc := NewService(cfg, p, NewBudgetTracker(q), q, nil, zerolog.Nop()).WithWorkspaceLister(q)
	checkPrompt := func(own, foreign string) {
		t.Helper()
		prompt := <-observed
		if !strings.Contains(prompt, "- CALLS: "+own) || strings.Contains(prompt, foreign) || strings.Contains(prompt, "ForeignWorkspaceOnly") {
			t.Fatalf("outbound graph crossed workspace boundary: %q", prompt)
		}
	}
	for i, tt := range cases {
		processed, _, failures, err := svc.RunOnce(ctx, tt.hash)
		if err != nil || processed != 1 || failures != 0 {
			t.Fatalf("bare-edge RunOnce processed=%d failures=%d error=%v", processed, failures, err)
		}
		checkPrompt(tt.dependency, cases[1-i].dependency)
		if err := q.NullifyGraphContextHashBySymbols(ctx, sqlc.NullifyGraphContextHashBySymbolsParams{WorkspaceHash: tt.hash, Column2: []string{"Shared"}}); err != nil {
			t.Fatal(err)
		}
		processed, failures = 0, 0
		svc.processGraphContextStale(ctx, tt.hash, &processed, &failures)
		if processed != 1 || failures != 0 {
			t.Fatalf("bare-edge graph re-summary processed=%d failures=%d", processed, failures)
		}
		checkPrompt(tt.dependency, cases[1-i].dependency)
		var summaries int
		if err := db.QueryRowContext(ctx, "SELECT COUNT(*) FROM documents WHERE workspace_hash=$1 AND tags @> ARRAY['symbol-summary']::text[] AND metadata->>'symbol_name'='Shared'", tt.hash).Scan(&summaries); err != nil {
			t.Fatal(err)
		}
		if summaries != 1 {
			t.Fatalf("workspace-local Shared summary count=%d", summaries)
		}
		if _, err := q.UpsertDocument(ctx, sqlc.UpsertDocumentParams{WorkspaceHash: tt.hash, ContentHash: tt.dependency + "-ordinary", Title: "Ordinary", Content: "Ordinary write after graph re-summary", SourcePath: tt.root + "/ordinary.md", Collection: "code"}); err != nil {
			t.Fatal(err)
		}
	}
	if requests.Load() != 4 || ledgerCount(t, g.ledger) != 4 || len(observed) != 0 {
		t.Fatalf("bare graph provider_requests=%d attempts=%d unconsumed_prompts=%d", requests.Load(), ledgerCount(t, g.ledger), len(observed))
	}
	t.Logf("extractor_bare_callees=true workspaces=2 shared_symbol_name=Shared colliding_foreign_source_node=excluded provider_requests=%d durable_attempts=%d stored_Shared_summaries=2 graph_resummaries=2 ordinary_writes=2", requests.Load(), ledgerCount(t, g.ledger))
}
