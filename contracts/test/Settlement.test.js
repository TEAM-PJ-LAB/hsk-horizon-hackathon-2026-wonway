const { expect } = require("chai");
const { ethers } = require("hardhat");
const { loadFixture, time } = require("@nomicfoundation/hardhat-network-helpers");
const { usd, krw, deployFixture, registerInvoice } = require("./helpers");

const Status = { None: 0, Open: 1, Paid: 2, Settled: 3, Cancelled: 4 };
const ref = (s) => ethers.id(s);

describe("SettlementRegistry: invoices", function () {
  it("registers an invoice under a deterministic id", async function () {
    const { registry, seller } = await loadFixture(deployFixture);
    const termsHash = ref("invoice-001");
    const expiry = (await time.latest()) + 3600;
    const id = await registry.computeInvoiceId(seller.address, termsHash, 7);

    await expect(registry.connect(seller).registerInvoice(termsHash, usd(3_000), expiry, 7))
      .to.emit(registry, "InvoiceRegistered")
      .withArgs(id, seller.address, usd(3_000), expiry, termsHash);

    const inv = await registry.getInvoice(id);
    expect(inv.payee).to.equal(seller.address);
    expect(inv.usdAmount).to.equal(usd(3_000));
    expect(inv.status).to.equal(Status.Open);
    expect(await registry.statusOf(id)).to.equal(Status.Open);
    expect(await registry.remainingUsd(id)).to.equal(usd(3_000));
    expect(await registry.invoiceCount()).to.equal(1n);
  });

  it("rejects duplicates, zero amounts and expiries in the past", async function () {
    const { registry, seller } = await loadFixture(deployFixture);
    const { termsHash, expiry } = await registerInvoice(registry, seller, usd(100));
    await expect(
      registry.connect(seller).registerInvoice(termsHash, usd(100), expiry, 1)
    ).to.be.revertedWithCustomError(registry, "InvoiceExists");
    await expect(
      registry.connect(seller).registerInvoice(termsHash, 0n, expiry, 2)
    ).to.be.revertedWithCustomError(registry, "InvalidAmount");
    await expect(
      registry.connect(seller).registerInvoice(termsHash, usd(100), await time.latest(), 3)
    ).to.be.revertedWithCustomError(registry, "InvalidExpiry");
  });

  it("gates sellers on the HSK Chain KYC SBT level when enabled", async function () {
    const { registry, seller } = await loadFixture(deployFixture);
    const Kyc = await ethers.getContractFactory("MockKycSBT");
    const kyc = await Kyc.deploy();
    await expect(registry.setKyc(kyc.target, 2)).to.emit(registry, "KycSet").withArgs(kyc.target, 2);

    const expiry = (await time.latest()) + 3600;
    const register = (nonce) => registry.connect(seller).registerInvoice(ref("kyc"), usd(100), expiry, nonce);

    expect(await registry.isKycOk(seller.address)).to.equal(false);
    await expect(register(1)).to.be.revertedWithCustomError(registry, "KycRequired");

    await kyc.setLevel(seller.address, 1); // verified, but below the required level
    await expect(register(1)).to.be.revertedWithCustomError(registry, "KycRequired");

    await kyc.setLevel(seller.address, 2);
    expect(await registry.isKycOk(seller.address)).to.equal(true);
    await expect(register(1)).to.emit(registry, "InvoiceRegistered");

    await registry.setKyc(ethers.ZeroAddress, 0); // gate off again
    expect(await registry.isKycOk(ethers.Wallet.createRandom().address)).to.equal(true);
  });

  it("marks an invoice paid only through the attester, once per payment reference", async function () {
    const { registry, seller, buyer, attester, other } = await loadFixture(deployFixture);
    const a = await registerInvoice(registry, seller, usd(100), { nonce: 1 });
    const b = await registerInvoice(registry, seller, usd(200), { nonce: 2 });

    await expect(
      registry.connect(other).attestPayment(a.id, ref("pay-1"), buyer.address)
    ).to.be.revertedWithCustomError(registry, "NotAttester");
    await expect(
      registry.connect(attester).attestPayment(a.id, ethers.ZeroHash, buyer.address)
    ).to.be.revertedWithCustomError(registry, "InvalidPaymentRef");

    await expect(registry.connect(attester).attestPayment(a.id, ref("pay-1"), buyer.address))
      .to.emit(registry, "PaymentAttested")
      .withArgs(a.id, buyer.address, ref("pay-1"));
    const inv = await registry.getInvoice(a.id);
    expect(inv.status).to.equal(Status.Paid);
    expect(inv.payer).to.equal(buyer.address);
    expect(inv.paidAt).to.equal(await time.latest());

    // one HSP payment cannot settle two invoices, and a paid invoice cannot be paid twice
    await expect(
      registry.connect(attester).attestPayment(b.id, ref("pay-1"), buyer.address)
    ).to.be.revertedWithCustomError(registry, "PaymentRefUsed");
    await expect(registry.connect(attester).attestPayment(a.id, ref("pay-2"), buyer.address))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.Paid);
  });

  it("refuses to attest an expired invoice", async function () {
    const { registry, seller, buyer, attester } = await loadFixture(deployFixture);
    const { id } = await registerInvoice(registry, seller, usd(100), { ttl: 60 });
    await time.increase(61);
    await expect(
      registry.connect(attester).attestPayment(id, ref("late"), buyer.address)
    ).to.be.revertedWithCustomError(registry, "InvoiceExpired");
  });

  it("lets only the seller cancel, and only while the invoice is open", async function () {
    const { registry, seller, buyer, attester, other } = await loadFixture(deployFixture);
    const a = await registerInvoice(registry, seller, usd(100), { nonce: 1 });
    await expect(registry.connect(other).cancel(a.id)).to.be.revertedWithCustomError(registry, "NotPayee");
    await expect(registry.connect(seller).cancel(a.id)).to.emit(registry, "InvoiceCancelled").withArgs(a.id);
    await expect(registry.connect(attester).attestPayment(a.id, ref("p"), buyer.address))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.Cancelled);

    const b = await registerInvoice(registry, seller, usd(100), { nonce: 2 });
    await registry.connect(attester).attestPayment(b.id, ref("p2"), buyer.address);
    await expect(registry.connect(seller).cancel(b.id))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.Paid);
  });

  it("accepts fills only from the desk and keeps admin setters owner-only", async function () {
    const { registry, seller, other } = await loadFixture(deployFixture);
    const { id } = await registerInvoice(registry, seller, usd(100));
    await expect(registry.connect(other).recordFill(id, usd(1), krw(1))).to.be.revertedWithCustomError(
      registry,
      "NotDesk"
    );
    const unauthorized = "OwnableUnauthorizedAccount";
    await expect(registry.connect(other).setDesk(other.address)).to.be.revertedWithCustomError(registry, unauthorized);
    await expect(registry.connect(other).setAttester(other.address)).to.be.revertedWithCustomError(
      registry,
      unauthorized
    );
    await expect(registry.connect(other).setKyc(other.address, 1)).to.be.revertedWithCustomError(
      registry,
      unauthorized
    );
    await expect(registry.setAttester(other.address)).to.emit(registry, "AttesterSet").withArgs(other.address);
  });
});

describe("FxDesk + SettlementRegistry: invoice settlement", function () {
  async function paidInvoiceFixture() {
    const ctx = await deployFixture();
    const inv = await registerInvoice(ctx.registry, ctx.seller, usd(3_000));
    await ctx.registry.connect(ctx.attester).attestPayment(inv.id, ref("hsp-payment-1"), ctx.buyer.address);
    return { ...ctx, id: inv.id };
  }

  it("delivers KRW to the seller slice by slice and settles the invoice", async function () {
    const { desk, registry, operator, seller, tKRW, tUSD, pool, id } = await loadFixture(paidInvoiceFixture);
    const slice = usd(1_000);
    let delivered = 0n;

    for (let i = 0; i < 3; i++) {
      const expectedOut = await pool.getAmountOut(tUSD.target, slice);
      const tx = desk.connect(operator).fillInvoice(id, slice, await desk.guardFloor(true, slice));
      await expect(tx).to.emit(desk, "InvoiceFilled").withArgs(id, seller.address, slice, expectedOut);
      delivered += expectedOut;
      await expect(tx)
        .to.emit(registry, "InvoiceFilled")
        .withArgs(id, slice, expectedOut, slice * BigInt(i + 1));
      if (i < 2) expect(await registry.statusOf(id)).to.equal(Status.Paid);
    }

    expect(await tKRW.balanceOf(seller.address)).to.equal(delivered);
    const inv = await registry.getInvoice(id);
    expect(inv.status).to.equal(Status.Settled);
    expect(inv.usdFilled).to.equal(usd(3_000));
    expect(inv.krwDelivered).to.equal(delivered);
    expect(inv.settledAt).to.equal(await time.latest());
    expect(await registry.remainingUsd(id)).to.equal(0n);

    // Within the 1% guard of the reference rate (3,000 USD = 4,200,000 KRW).
    expect(delivered).to.be.greaterThanOrEqual(krw(4_158_000));
    expect(delivered).to.be.lessThan(krw(4_200_000));
  });

  it("emits InvoiceSettled with the totals on the final slice", async function () {
    const { desk, registry, operator, id } = await loadFixture(paidInvoiceFixture);
    const fill = async (amount) => desk.connect(operator).fillInvoice(id, amount, await desk.guardFloor(true, amount));
    await fill(usd(2_000));
    const tx = await fill(usd(1_000));
    const inv = await registry.getInvoice(id);
    await expect(tx).to.emit(registry, "InvoiceSettled").withArgs(id, usd(3_000), inv.krwDelivered);
  });

  it("does not count invoice payouts as a trading loss", async function () {
    const { desk, operator, id } = await loadFixture(paidInvoiceFixture);
    const peakBefore = await desk.peakNavUsd();
    const slice = usd(1_000);
    await desk.connect(operator).fillInvoice(id, slice, await desk.guardFloor(true, slice));
    expect(await desk.peakNavUsd()).to.equal(peakBefore - slice);
    expect(await desk.navUsd()).to.equal(peakBefore - slice);
    expect(await desk.paused()).to.equal(false);
  });

  it("refuses to fill invoices that are unpaid, unknown, settled or overfilled", async function () {
    const { desk, registry, operator, seller, id } = await loadFixture(paidInvoiceFixture);
    const open = await registerInvoice(registry, seller, usd(500), { nonce: 99 });
    const fill = async (invoiceId, amount) =>
      desk.connect(operator).fillInvoice(invoiceId, amount, await desk.guardFloor(true, amount));

    await expect(fill(open.id, usd(100)))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.Open);
    await expect(fill(ref("unknown"), usd(100)))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.None);
    await expect(fill(id, usd(3_001)))
      .to.be.revertedWithCustomError(registry, "Overfill")
      .withArgs(usd(3_001), usd(3_000));

    await fill(id, usd(3_000));
    await expect(fill(id, usd(1)))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.Settled);
  });

  it("fills an invoice from desk inventory at a quoted spread, without touching the venue", async function () {
    const { desk, registry, operator, seller, tKRW, tUSD, pool, id } = await loadFixture(paidInvoiceFixture);
    const usdIn = usd(3_000);
    const refOut = krw(4_200_000);
    const krwOut = (refOut * 9980n) / 10000n; // 20 bps desk spread
    const reservesBefore = await pool.getReserves();
    const peakBefore = await desk.peakNavUsd();

    const tx = desk.connect(operator).fillInvoiceInternal(id, usdIn, krwOut);
    await expect(tx).to.emit(desk, "InternalFill").withArgs(id, usdIn, krwOut, refOut);
    await expect(tx).to.emit(desk, "InvoiceFilled").withArgs(id, seller.address, usdIn, krwOut);
    await expect(tx).to.emit(registry, "InvoiceSettled").withArgs(id, usdIn, krwOut);

    expect(await tKRW.balanceOf(seller.address)).to.equal(krwOut);
    expect(await tKRW.balanceOf(desk.target)).to.equal(krw(140_000_000) - krwOut);
    expect(await tUSD.balanceOf(desk.target)).to.equal(usd(100_000));
    expect(await pool.getReserves()).to.deep.equal(reservesBefore);

    // The desk keeps the 20 bps spread: NAV ends 6 USD above the adjusted baseline.
    expect(await desk.navUsd()).to.equal(peakBefore - usdIn + usd(6));
    expect(await desk.peakNavUsd()).to.equal(peakBefore - usdIn + usd(6));
    expect(await desk.paused()).to.equal(false);
  });

  it("bounds an inventory fill between the deviation guard and the reference value", async function () {
    const { desk, registry, operator, other, id } = await loadFixture(paidInvoiceFixture);
    const usdIn = usd(1_000);
    const refOut = krw(1_400_000);
    const floor = await desk.guardFloor(true, usdIn);

    await expect(desk.connect(operator).fillInvoiceInternal(id, usdIn, floor - 1n))
      .to.be.revertedWithCustomError(desk, "MinOutBelowGuard")
      .withArgs(floor - 1n, floor);
    await expect(desk.connect(operator).fillInvoiceInternal(id, usdIn, refOut + 1n))
      .to.be.revertedWithCustomError(desk, "AboveReference")
      .withArgs(refOut + 1n, refOut);
    await expect(desk.connect(other).fillInvoiceInternal(id, usdIn, refOut)).to.be.revertedWithCustomError(
      desk,
      "NotOperator"
    );
    await expect(desk.connect(operator).fillInvoiceInternal(id, usd(10_001), refOut)).to.be.revertedWithCustomError(
      desk,
      "PerTradeCapExceeded"
    );
    await expect(desk.connect(operator).fillInvoiceInternal(ref("unknown"), usdIn, refOut))
      .to.be.revertedWithCustomError(registry, "WrongStatus")
      .withArgs(Status.None);

    // Both bounds are inclusive.
    await desk.connect(operator).fillInvoiceInternal(id, usdIn, floor);
    await desk.connect(operator).fillInvoiceInternal(id, usdIn, refOut);
    expect(await registry.remainingUsd(id)).to.equal(usd(1_000));
  });

  it("applies the desk limits to invoice fills", async function () {
    const { desk, registry, operator, seller, buyer, attester, other } = await loadFixture(paidInvoiceFixture);
    const big = await registerInvoice(registry, seller, usd(20_000), { nonce: 5 });
    await registry.connect(attester).attestPayment(big.id, ref("hsp-payment-2"), buyer.address);

    await expect(desk.connect(operator).fillInvoice(big.id, usd(10_001), 0n)).to.be.revertedWithCustomError(
      desk,
      "PerTradeCapExceeded"
    );
    await expect(desk.connect(operator).fillInvoice(big.id, usd(1_000), 0n)).to.be.revertedWithCustomError(
      desk,
      "MinOutBelowGuard"
    );
    await expect(desk.connect(other).fillInvoice(big.id, usd(1_000), 0n)).to.be.revertedWithCustomError(
      desk,
      "NotOperator"
    );
    await desk.connect(operator).pause();
    await expect(desk.connect(operator).fillInvoice(big.id, usd(1_000), 0n)).to.be.revertedWithCustomError(
      desk,
      "IsPaused"
    );
  });
});
