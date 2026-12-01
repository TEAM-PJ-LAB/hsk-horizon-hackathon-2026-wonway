const { expect } = require("chai");
const { ethers } = require("hardhat");
const { deployStack } = require("../scripts/deploy");
const { constructorArgs, SOURCES } = require("../scripts/params");

// The explorer only accepts a verification if the constructor arguments are the ones the
// contract was deployed with. This replays deploy.js and checks every creation transaction
// against what verify.js would submit.
describe("verify.js constructor arguments", function () {
  it("reproduce every creation transaction of deploy.js", async function () {
    const deployment = await deployStack({ env: {}, log: () => {} });
    const args = constructorArgs(deployment);

    const creations = new Map();
    const latest = await ethers.provider.getBlockNumber();
    for (let n = 0; n <= latest; n++) {
      const block = await ethers.provider.getBlock(n, true);
      for (const tx of block.prefetchedTransactions) {
        if (tx.to !== null) continue;
        const receipt = await ethers.provider.getTransactionReceipt(tx.hash);
        creations.set(receipt.contractAddress, tx.data);
      }
    }

    expect(Object.keys(SOURCES)).to.have.members(Object.keys(deployment.contracts));
    for (const [name, fqn] of Object.entries(SOURCES)) {
      const factory = await ethers.getContractFactory(fqn);
      const expected = (await factory.getDeployTransaction(...args[name])).data;
      expect(creations.get(deployment.contracts[name]), name).to.equal(expected);
    }
  });
});
