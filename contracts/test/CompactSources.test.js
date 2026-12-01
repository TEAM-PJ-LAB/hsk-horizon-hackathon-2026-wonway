const { expect } = require("chai");
const hre = require("hardhat");
const solc = require("solc");
const { stripComments, compactInput, withoutMetadata } = require("../scripts/compact-sources");

// The explorer accepts the compacted sources as a partial match only if they compile to the same
// code as the deployed contract, apart from the metadata hash.
describe("compact-sources (explorer size limit)", function () {
  this.timeout(120_000);

  it("removes comments but not comment-like text inside strings", function () {
    const src = '// SPDX-License-Identifier: MIT\n/** doc */\ncontract A { // note\n  string s = "a // b /* c */";\n  /* x */ uint y; }\n';
    expect(stripComments(src)).to.equal('// SPDX-License-Identifier: MIT\ncontract A {\n string s = "a // b /* c */";\n uint y; }\n');
  });

  it("FxDesk: compacted input fits the explorer and compiles to the deployed code", async function () {
    const input = await hre.run("verify:etherscan-get-minimal-input", { sourceName: "contracts/FxDesk.sol" });
    const compact = compactInput(input);
    for (const name of Object.keys(input.sources).filter((n) => n.startsWith("contracts/"))) {
      expect(compact.sources[name].content, name).to.equal(input.sources[name].content);
    }
    const form = new URLSearchParams({ sourceCode: JSON.stringify(compact) }).toString();
    // Measured on testnet-explorer.hskchain.net: 90 KB request bodies pass, 110 KB get HTTP 413.
    expect(form.length).to.be.below(80_000);

    const output = JSON.parse(solc.compile(JSON.stringify(compact)));
    const errors = (output.errors || []).filter((e) => e.severity === "error");
    expect(errors, errors.map((e) => e.formattedMessage).join("\n")).to.be.empty;
    const compiled = output.contracts["contracts/FxDesk.sol"].FxDesk.evm;
    const artifact = await hre.artifacts.readArtifact("contracts/FxDesk.sol:FxDesk");
    expect(withoutMetadata(compiled.bytecode.object)).to.equal(withoutMetadata(artifact.bytecode));
    expect(withoutMetadata(compiled.deployedBytecode.object)).to.equal(withoutMetadata(artifact.deployedBytecode));
    expect(compiled.bytecode.object).to.not.equal(artifact.bytecode.slice(2)); // only the metadata differs
  });
});
