// Package shapesurfacepayload adapts reply copy and UI surface payloads for web, messaging, and voice. The Go version of `shape_surface_payload` in `surface_karya/customer_agent.py`.
package shapesurfacepayload

import (
	"regexp"
	"strings"
)

var (
	urlPattern      = regexp.MustCompile(`https?://\S+`)
	markdownPattern = regexp.MustCompile(`[*_` + "`" + `~]+`)
	spacePattern    = regexp.MustCompile(`\s+`)
)

// ShapeSurfacePayload adapts reply text and action metadata into a channel-specific UI surface payload.
func ShapeSurfacePayload(channel string, replyText string, quickReplies []string, toolOutput map[string]any) (string, map[string]any) {
	if channel == "voice" {
		cleaned := markdownPattern.ReplaceAllString(replyText, "")
		cleaned = urlPattern.ReplaceAllString(cleaned, "")
		spoken := strings.TrimSpace(spacePattern.ReplaceAllString(cleaned, " "))
		return spoken, map[string]any{
			"surface_type": "speech",
			"ssml_ready":   true,
			"actions":      []string{},
		}
	}

	if channel == "messaging" {
		actions := make([]string, 0, 3)
		for _, item := range quickReplies {
			trimmed := strings.TrimSpace(item)
			if trimmed == "" {
				continue
			}
			actions = append(actions, trimmed)
			if len(actions) == 3 {
				break
			}
		}
		return replyText, map[string]any{
			"surface_type": "quick_reply",
			"actions":      actions,
		}
	}

	actions := make([]string, len(quickReplies))
	copy(actions, quickReplies)

	data := make(map[string]any, len(toolOutput))
	for k, v := range toolOutput {
		data[k] = v
	}

	return replyText, map[string]any{
		"surface_type": "card",
		"actions":      actions,
		"data":         data,
	}
}
