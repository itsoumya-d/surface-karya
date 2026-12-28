package shapesurfacepayload

import "testing"

func TestNormalWebChannelBuildsCardPayload(t *testing.T) {
	text, payload := ShapeSurfacePayload("web", "Order confirmed.", []string{"Track"}, map[string]any{"order_id": "A-101"})
	if text != "Order confirmed." {
		t.Fatalf("got text %q, want %q", text, "Order confirmed.")
	}
	if payload["surface_type"] != "card" {
		t.Fatalf("got surface_type %v, want card", payload["surface_type"])
	}
	data, ok := payload["data"].(map[string]any)
	if !ok || data["order_id"] != "A-101" {
		t.Fatalf("unexpected card data: %#v", payload["data"])
	}
}

func TestVoiceStripsMarkdownAndURLs(t *testing.T) {
	text, payload := ShapeSurfacePayload("voice", "Your *order* is **here**: https://example.com/1  now.", []string{"Tap"}, map[string]any{"a": 1})
	want := "Your order is here: now."
	if text != want {
		t.Fatalf("got %q, want %q", text, want)
	}
	if payload["surface_type"] != "speech" || payload["ssml_ready"] != true {
		t.Fatalf("unexpected voice payload: %#v", payload)
	}
	actions, ok := payload["actions"].([]string)
	if !ok || len(actions) != 0 {
		t.Fatalf("voice actions must be empty slice, got %#v", payload["actions"])
	}
}

func TestLimitMessagingCapsQuickRepliesAtThree(t *testing.T) {
	text, payload := ShapeSurfacePayload("messaging", "Pick one", []string{"  One ", "", "Two", "Three", "Four"}, nil)
	if text != "Pick one" {
		t.Fatalf("got text %q, want Pick one", text)
	}
	actions, ok := payload["actions"].([]string)
	if !ok || len(actions) != 3 {
		t.Fatalf("got %#v, want 3 trimmed actions", payload["actions"])
	}
	if actions[0] != "One" || actions[1] != "Two" || actions[2] != "Three" {
		t.Fatalf("unexpected action order: %#v", actions)
	}
}

func TestEmptyInputsReturnNonNilCollections(t *testing.T) {
	text, payload := ShapeSurfacePayload("messaging", "", []string{"   ", "\t"}, nil)
	if text != "" {
		t.Fatalf("got %q, want empty string", text)
	}
	actions, ok := payload["actions"].([]string)
	if !ok || actions == nil || len(actions) != 0 {
		t.Fatalf("want empty non-nil actions, got %#v", payload["actions"])
	}

	_, webPayload := ShapeSurfacePayload("web", "", nil, nil)
	data, ok := webPayload["data"].(map[string]any)
	if !ok || data == nil || len(data) != 0 {
		t.Fatalf("want empty non-nil data map, got %#v", webPayload["data"])
	}
}

func TestUnicodeAndDuplicateRepliesPreserved(t *testing.T) {
	text, _ := ShapeSurfacePayload("voice", "Namaste 🙏 *Kolkata* https://example.com/नमस्ते done", nil, nil)
	if text != "Namaste 🙏 Kolkata done" {
		t.Fatalf("got %q, want %q", text, "Namaste 🙏 Kolkata done")
	}

	_, msg := ShapeSurfacePayload("messaging", "Again?", []string{"Retry", "Retry", "Cancel"}, nil)
	actions := msg["actions"].([]string)
	if len(actions) != 3 || actions[0] != "Retry" || actions[1] != "Retry" || actions[2] != "Cancel" {
		t.Fatalf("duplicates or order changed: %#v", actions)
	}
}

func TestInvalidChannelFallsBackToCard(t *testing.T) {
	text, payload := ShapeSurfacePayload("sms-unknown", "Fallback", []string{"OK"}, map[string]any{"fallback": true})
	if text != "Fallback" || payload["surface_type"] != "card" {
		t.Fatalf("got (%q, %#v), want card fallback", text, payload)
	}
}
