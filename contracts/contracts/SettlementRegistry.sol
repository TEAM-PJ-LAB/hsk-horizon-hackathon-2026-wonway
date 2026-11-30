// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {IKycSBT} from "./interfaces/IKycSBT.sol";

/// @title SettlementRegistry
/// @notice On-chain record of every WonWay invoice: registered by the seller agent,
///         marked paid once the HSP payment is verified, and settled once the FX desk
///         has delivered KRW to the seller. Each step emits an auditable event.
/// @dev Trust model (kept explicit on purpose): `attester` is the settlement agent that
///      verified the HSP payment off-chain through the HSP gateway. A payment reference
///      can be used for exactly one invoice.
contract SettlementRegistry is Ownable {
    enum Status {
        None,
        Open,
        Paid,
        Settled,
        Cancelled
    }

    struct Invoice {
        address payee; // seller wallet that receives KRW
        address payer; // buyer wallet, set when the payment is attested
        uint256 usdAmount; // invoice amount, USD token units
        uint256 usdFilled; // USD converted so far
        uint256 krwDelivered; // KRW delivered to the payee so far
        uint64 createdAt;
        uint64 expiry; // payment must be attested before this time
        uint64 paidAt;
        uint64 settledAt;
        bytes32 termsHash; // hash of the off-chain payment terms / invoice document
        bytes32 paymentRef; // hash of the HSP payment identifier
        Status status;
    }

    address public attester;
    address public desk;

    /// @notice HSK Chain KYC SBT. address(0) disables the gate.
    IKycSBT public kyc;
    uint8 public minKycLevel;

    uint256 public invoiceCount;
    mapping(bytes32 => bool) public paymentRefUsed;
    mapping(bytes32 => Invoice) private _invoices;

    event AttesterSet(address indexed attester);
    event DeskSet(address indexed desk);
    event KycSet(address indexed kyc, uint8 minLevel);
    event InvoiceRegistered(
        bytes32 indexed id,
        address indexed payee,
        uint256 usdAmount,
        uint64 expiry,
        bytes32 termsHash
    );
    event PaymentAttested(bytes32 indexed id, address indexed payer, bytes32 paymentRef);
    event InvoiceFilled(bytes32 indexed id, uint256 usdIn, uint256 krwOut, uint256 usdFilled);
    event InvoiceSettled(bytes32 indexed id, uint256 usdAmount, uint256 krwDelivered);
    event InvoiceCancelled(bytes32 indexed id);

    error NotAttester();
    error NotDesk();
    error NotPayee();
    error InvalidAmount();
    error InvalidExpiry();
    error InvalidPaymentRef();
    error InvoiceExists();
    error InvoiceExpired();
    error KycRequired();
    error Overfill(uint256 requested, uint256 remaining);
    error PaymentRefUsed();
    error WrongStatus(Status current);

    modifier onlyAttester() {
        if (msg.sender != attester) revert NotAttester();
        _;
    }

    modifier onlyDesk() {
        if (msg.sender != desk) revert NotDesk();
        _;
    }

    constructor(address owner_, address attester_) Ownable(owner_) {
        attester = attester_;
        emit AttesterSet(attester_);
    }

    // ------------------------------------------------------------------ admin

    function setAttester(address attester_) external onlyOwner {
        attester = attester_;
        emit AttesterSet(attester_);
    }

    function setDesk(address desk_) external onlyOwner {
        desk = desk_;
        emit DeskSet(desk_);
    }

    function setKyc(address kyc_, uint8 minLevel) external onlyOwner {
        kyc = IKycSBT(kyc_);
        minKycLevel = minLevel;
        emit KycSet(kyc_, minLevel);
    }

    // ------------------------------------------------------------------ views

    function computeInvoiceId(address payee, bytes32 termsHash, uint256 nonce) public pure returns (bytes32) {
        return keccak256(abi.encode(payee, termsHash, nonce));
    }

    function getInvoice(bytes32 id) external view returns (Invoice memory) {
        return _invoices[id];
    }

    function payeeOf(bytes32 id) external view returns (address) {
        return _invoices[id].payee;
    }

    function statusOf(bytes32 id) external view returns (Status) {
        return _invoices[id].status;
    }

    function remainingUsd(bytes32 id) external view returns (uint256) {
        Invoice storage inv = _invoices[id];
        return inv.usdAmount - inv.usdFilled;
    }

    function isKycOk(address account) public view returns (bool) {
        if (address(kyc) == address(0)) return true;
        (bool ok, uint8 level) = kyc.isHuman(account);
        return ok && level >= minKycLevel;
    }

    // ------------------------------------------------------------------ flow

    /// @notice Step 1. The seller agent publishes its payment terms on-chain.
    function registerInvoice(
        bytes32 termsHash,
        uint256 usdAmount,
        uint64 expiry,
        uint256 nonce
    ) external returns (bytes32 id) {
        if (usdAmount == 0) revert InvalidAmount();
        if (expiry <= block.timestamp) revert InvalidExpiry();
        if (!isKycOk(msg.sender)) revert KycRequired();

        id = computeInvoiceId(msg.sender, termsHash, nonce);
        Invoice storage inv = _invoices[id];
        if (inv.status != Status.None) revert InvoiceExists();

        inv.payee = msg.sender;
        inv.usdAmount = usdAmount;
        inv.createdAt = uint64(block.timestamp);
        inv.expiry = expiry;
        inv.termsHash = termsHash;
        inv.status = Status.Open;
        invoiceCount += 1;

        emit InvoiceRegistered(id, msg.sender, usdAmount, expiry, termsHash);
    }

    /// @notice Step 2. The settlement agent attests that the HSP payment for this invoice cleared.
    function attestPayment(bytes32 id, bytes32 paymentRef, address payer) external onlyAttester {
        Invoice storage inv = _invoices[id];
        if (inv.status != Status.Open) revert WrongStatus(inv.status);
        if (block.timestamp >= inv.expiry) revert InvoiceExpired();
        if (paymentRef == bytes32(0)) revert InvalidPaymentRef();
        if (paymentRefUsed[paymentRef]) revert PaymentRefUsed();

        paymentRefUsed[paymentRef] = true;
        inv.paymentRef = paymentRef;
        inv.payer = payer;
        inv.paidAt = uint64(block.timestamp);
        inv.status = Status.Paid;

        emit PaymentAttested(id, payer, paymentRef);
    }

    /// @notice Step 3. Called by the FX desk for every conversion slice delivered to the payee.
    function recordFill(bytes32 id, uint256 usdIn, uint256 krwOut) external onlyDesk {
        Invoice storage inv = _invoices[id];
        if (inv.status != Status.Paid) revert WrongStatus(inv.status);
        if (usdIn == 0) revert InvalidAmount();
        uint256 remaining = inv.usdAmount - inv.usdFilled;
        if (usdIn > remaining) revert Overfill(usdIn, remaining);

        inv.usdFilled += usdIn;
        inv.krwDelivered += krwOut;
        emit InvoiceFilled(id, usdIn, krwOut, inv.usdFilled);

        if (inv.usdFilled == inv.usdAmount) {
            inv.status = Status.Settled;
            inv.settledAt = uint64(block.timestamp);
            emit InvoiceSettled(id, inv.usdAmount, inv.krwDelivered);
        }
    }

    /// @notice The seller can withdraw an invoice that has not been paid yet.
    function cancel(bytes32 id) external {
        Invoice storage inv = _invoices[id];
        if (msg.sender != inv.payee) revert NotPayee();
        if (inv.status != Status.Open) revert WrongStatus(inv.status);
        inv.status = Status.Cancelled;
        emit InvoiceCancelled(id);
    }
}
