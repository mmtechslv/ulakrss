/** Incremental Server-Sent Events (SSE) parser for fetch ReadableStreams. */

export interface SSEEvent {
  event: string;
  data: string;
}

export class SSEParser {
  private buffer = "";

  push(chunk: string): SSEEvent[] {
    this.buffer += chunk.replace(/\r\n/g, "\n");
    const events: SSEEvent[] = [];

    let boundary = this.buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const rawBlock = this.buffer.slice(0, boundary);
      this.buffer = this.buffer.slice(boundary + 2);
      const parsed = this.parseBlock(rawBlock);
      if (parsed) {
        events.push(parsed);
      }
      boundary = this.buffer.indexOf("\n\n");
    }
    return events;
  }

  flush(): SSEEvent[] {
    const trimmed = this.buffer.trim();
    this.buffer = "";
    if (!trimmed) return [];
    const parsed = this.parseBlock(trimmed);
    return parsed ? [parsed] : [];
  }

  private parseBlock(block: string): SSEEvent | null {
    let event = "message";
    const dataLines: string[] = [];

    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        event = line.slice(6).trim() || "message";
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return null;
    return { event, data: dataLines.join("\n") };
  }
}
