import { createSseParser } from "./sse";

describe("createSseParser", () => {
  it("parses events split across chunks and ignores comments/pings", () => {
    const got: { id?: string; event?: string; data: string }[] = [];
    const parse = createSseParser((e) => got.push(e));
    parse(": ping\n\nid: 1-0\nevent: project.cr");
    parse("eated\ndata: {\"a\":1}\n\n");
    parse("id: 2-0\r\ndata: line1\r\ndata: line2\r\n\r\n");
    expect(got).toEqual([
      { id: "1-0", event: "project.created", data: '{"a":1}' },
      { id: "2-0", data: "line1\nline2" },
    ]);
  });
});
