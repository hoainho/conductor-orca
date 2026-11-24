package codesummarize

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"github.com/nano-brain/nano-brain/internal/config"
	"github.com/rs/zerolog"
)

// Runs unchanged against pinned upstream before applying the outbound guard.
func TestSendBudgetUnscopedCannotSend(t *testing.T) {
	var received atomic.Int64
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		received.Add(1)
		w.Write([]byte(`{"choices":[{"message":{"content":"{\"summaries\":[]}"}}]}`))
	}))
	defer server.Close()
	p := NewLLMProvider(config.CodeSummarizationConfig{ProviderURL: server.URL, Model: "MiniMax-M3.1-Flash"}, zerolog.Nop())
	_, err := p.SummarizeBatch(context.Background(), []SymbolForSummary{{Name: "Synthetic", File: "synthetic.go", Code: "func Synthetic() {}"}}, nil)
	if err == nil || received.Load() != 0 {
		t.Fatalf("unscoped content escaped: error=%v provider_requests=%d; want refusal and 0", err, received.Load())
	}
}
