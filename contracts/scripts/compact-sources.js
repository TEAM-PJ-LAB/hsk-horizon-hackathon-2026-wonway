// Shrinks a Solidity standard-JSON input for explorers that cap request size (the HSK testnet
// explorer rejects bodies over ~100 KB). Comments are removed from library files only; the
// project's own files under contracts/ are kept verbatim so they stay readable on the explorer.
//
// Comments change only the metadata hash at the end of the bytecode, so the explorer reports a
// partial match (same code, different metadata). test/CompactSources.test.js checks this.

// Removes // and /* */ comments outside string literals, keeps the SPDX line, drops blank lines
// and shortens indentation.
function stripComments(source) {
  let out = "";
  let i = 0;
  while (i < source.length) {
    const c = source[i];
    const next = source[i + 1];
    if (c === '"' || c === "'") {
      let j = i + 1;
      while (j < source.length && source[j] !== c) j += source[j] === "\\" ? 2 : 1;
      out += source.slice(i, j + 1);
      i = j + 1;
    } else if (c === "/" && next === "/") {
      const end = source.indexOf("\n", i);
      const comment = source.slice(i, end === -1 ? source.length : end);
      if (comment.startsWith("// SPDX-License-Identifier:")) out += comment;
      i = end === -1 ? source.length : end;
    } else if (c === "/" && next === "*") {
      const end = source.indexOf("*/", i + 2);
      i = end === -1 ? source.length : end + 2;
    } else {
      out += c;
      i += 1;
    }
  }
  return out
    .split("\n")
    .map((line) => line.replace(/\s+$/, ""))
    .filter((line) => line.length > 0)
    .map((line) => {
      // Keep the nesting visible with one space per 4-space indent level.
      const indent = line.match(/^ */)[0].length;
      return " ".repeat(Math.ceil(indent / 4)) + line.slice(indent);
    })
    .join("\n") + "\n";
}

function compactInput(input, keepPrefix = "contracts/") {
  const sources = {};
  for (const [name, { content }] of Object.entries(input.sources)) {
    sources[name] = { content: name.startsWith(keepPrefix) ? content : stripComments(content) };
  }
  return { ...input, sources };
}

// Drops the CBOR metadata that solc appends to the bytecode (its length is in the last 2 bytes).
function withoutMetadata(bytecode) {
  const hex = bytecode.replace(/^0x/, "");
  const cborBytes = parseInt(hex.slice(-4), 16);
  return hex.slice(0, hex.length - (cborBytes + 2) * 2);
}

module.exports = { stripComments, compactInput, withoutMetadata };
