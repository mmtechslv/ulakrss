import { describe, expect, test } from "bun:test";
import { SSEParser } from "../src/sse";

describe("SSEParser", () => {
  test("parses multi-chunk SSE events including sources, delta, and done", () => {
    const parser = new SSEParser();
    const part1 = parser.push('event: sources\ndata: {"sources":[{"entry_id":"1"}]}\n\nevent: del');
    expect(part1).toEqual([
      { event: "sources", data: '{"sources":[{"entry_id":"1"}]}' },
    ]);

    const part2 = parser.push('ta\ndata: {"content":"Hello "}\n\nevent: done\ndata: {"model_used":"gpt"}\n\n');
    expect(part2).toEqual([
      { event: "delta", data: '{"content":"Hello "}' },
      { event: "done", data: '{"model_used":"gpt"}' },
    ]);
    expect(parser.flush()).toEqual([]);
  });

  test("ignores comments and handles CRLF line endings", () => {
    const parser = new SSEParser();
    const events = parser.push(": keepalive\r\nevent: status\r\ndata: {\"status\":\"completed\"}\r\n\r\n");
    expect(events).toEqual([{ event: "status", data: '{"status":"completed"}' }]);
  });
});
