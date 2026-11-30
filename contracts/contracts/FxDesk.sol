// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC20Metadata} from "@openzeppelin/contracts/token/ERC20/extensions/IERC20Metadata.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ISwapAdapter} from "./interfaces/ISwapAdapter.sol";
import {SettlementRegistry} from "./SettlementRegistry.sol";

/// @title FxDesk
/// @notice KRW/USD FX desk vault operated by an AI agent. The agent (operator) can only
///         trade through this contract, and every trade is checked against limits the
///         agent cannot change:
///           - reference-rate freshness and a jump guard on rate updates
///           - per-trade and daily volume caps (USD value)
///           - a deviation guard: execution may not be worse than the reference rate
///             by more than `maxDeviationBps`
///           - a drawdown breaker that pauses the desk (stop-loss on mark-to-reference NAV)
///         The operator can never withdraw funds; only the owner can.
/// @dev Amounts: USD token units and KRW token units. The reference rate is KRW per 1 USD,
///      1e18 fixed point (1,400 KRW/USD = 1400e18).
contract FxDesk is Ownable, ReentrancyGuard {
    using SafeERC20 for IERC20;

    struct Limits {
        uint256 perTradeCapUsd; // max USD value of a single trade
        uint256 dailyCapUsd; // max USD value traded per UTC day
        uint16 maxDeviationBps; // max execution shortfall vs reference rate
        uint16 maxRateJumpBps; // max change of the reference rate per update
        uint16 maxDrawdownBps; // NAV drop from peak that trips the breaker
        uint32 maxRateAge; // seconds after which the reference rate is stale
    }

    uint256 private constant BPS = 10_000;
    uint256 private constant RATE_UNIT = 1e18;

    uint16 public constant MAX_DEVIATION_BPS = 1_000; // 10%
    uint16 public constant MAX_RATE_JUMP_BPS = 2_000; // 20%
    uint16 public constant MAX_DRAWDOWN_BPS = 5_000; // 50%
    uint32 public constant MAX_RATE_AGE = 1 days;

    IERC20 public immutable usd;
    IERC20 public immutable krw;
    SettlementRegistry public immutable registry;
    uint256 private immutable _usdUnit; // 10 ** usd decimals
    uint256 private immutable _krwUnit; // 10 ** krw decimals

    ISwapAdapter public adapter;
    address public operator;
    address public rateUpdater;

    uint256 public refRateE18;
    uint64 public refRateUpdatedAt;

    Limits public limits;

    bool public paused;
    uint256 public peakNavUsd;
    uint64 public volumeDay;
    uint256 public volumeUsdToday;

    event AdapterSet(address indexed adapter);
    event OperatorSet(address indexed operator);
    event RateUpdaterSet(address indexed rateUpdater);
    event LimitsUpdated(Limits limits);
    event RateUpdated(uint256 oldRateE18, uint256 newRateE18, address indexed by);
    event Deposited(uint256 usdAmount, uint256 krwAmount);
    event Withdrawn(uint256 usdAmount, uint256 krwAmount, address indexed to);
    event Swapped(bool indexed usdToKrw, uint256 amountIn, uint256 amountOut, uint256 refOut, uint256 refRateE18);
    event InvoiceFilled(bytes32 indexed id, address indexed payee, uint256 usdIn, uint256 krwOut);
    event InternalFill(bytes32 indexed id, uint256 usdIn, uint256 krwOut, uint256 refOut);
    event Paused(address indexed by);
    event Unpaused(address indexed by);
    event PeakReset(uint256 peakNavUsd);
    event DrawdownBreakerTripped(uint256 navUsd, uint256 peakNavUsd);

    error AboveReference(uint256 krwOut, uint256 refOut);
    error DailyCapExceeded(uint256 usedUsd, uint256 tradeUsd, uint256 capUsd);
    error InsufficientOutput(uint256 amountOut, uint256 minOut);
    error InvalidLimits();
    error InvalidRate();
    error IsPaused();
    error MinOutBelowGuard(uint256 minOut, uint256 guardFloor);
    error NotOperator();
    error NotRateUpdater();
    error PerTradeCapExceeded(uint256 tradeUsd, uint256 capUsd);
    error RateJumpTooLarge(uint256 oldRateE18, uint256 newRateE18);
    error StaleRate(uint256 age, uint256 maxAge);
    error ZeroAddress();
    error ZeroAmount();

    modifier onlyOperator() {
        if (msg.sender != operator) revert NotOperator();
        _;
    }

    constructor(
        address owner_,
        address usd_,
        address krw_,
        address registry_,
        address adapter_,
        address operator_,
        address rateUpdater_,
        uint256 initialRateE18_,
        Limits memory limits_
    ) Ownable(owner_) {
        if (usd_ == address(0) || krw_ == address(0) || registry_ == address(0) || adapter_ == address(0)) {
            revert ZeroAddress();
        }
        if (initialRateE18_ == 0) revert InvalidRate();

        usd = IERC20(usd_);
        krw = IERC20(krw_);
        registry = SettlementRegistry(registry_);
        _usdUnit = 10 ** IERC20Metadata(usd_).decimals();
        _krwUnit = 10 ** IERC20Metadata(krw_).decimals();

        adapter = ISwapAdapter(adapter_);
        operator = operator_;
        rateUpdater = rateUpdater_;
        refRateE18 = initialRateE18_;
        refRateUpdatedAt = uint64(block.timestamp);
        _setLimits(limits_);

        emit AdapterSet(adapter_);
        emit OperatorSet(operator_);
        emit RateUpdaterSet(rateUpdater_);
        emit RateUpdated(0, initialRateE18_, msg.sender);
    }

    // ------------------------------------------------------------------ admin (owner)

    function setAdapter(address adapter_) external onlyOwner {
        if (adapter_ == address(0)) revert ZeroAddress();
        adapter = ISwapAdapter(adapter_);
        emit AdapterSet(adapter_);
    }

    function setOperator(address operator_) external onlyOwner {
        operator = operator_;
        emit OperatorSet(operator_);
    }

    function setRateUpdater(address rateUpdater_) external onlyOwner {
        rateUpdater = rateUpdater_;
        emit RateUpdaterSet(rateUpdater_);
    }

    function setLimits(Limits calldata limits_) external onlyOwner {
        _setLimits(limits_);
    }

    /// @notice Owner override for the reference rate (no jump guard).
    function forceSetRate(uint256 newRateE18) external onlyOwner {
        if (newRateE18 == 0) revert InvalidRate();
        emit RateUpdated(refRateE18, newRateE18, msg.sender);
        refRateE18 = newRateE18;
        refRateUpdatedAt = uint64(block.timestamp);
    }

    function deposit(uint256 usdAmount, uint256 krwAmount) external onlyOwner nonReentrant {
        if (usdAmount == 0 && krwAmount == 0) revert ZeroAmount();
        if (usdAmount > 0) usd.safeTransferFrom(msg.sender, address(this), usdAmount);
        if (krwAmount > 0) krw.safeTransferFrom(msg.sender, address(this), krwAmount);
        peakNavUsd += usdAmount + krwToUsdAtRef(krwAmount);
        emit Deposited(usdAmount, krwAmount);
    }

    function withdraw(uint256 usdAmount, uint256 krwAmount, address to) external onlyOwner nonReentrant {
        if (to == address(0)) revert ZeroAddress();
        if (usdAmount == 0 && krwAmount == 0) revert ZeroAmount();
        _reducePeak(usdAmount + krwToUsdAtRef(krwAmount));
        if (usdAmount > 0) usd.safeTransfer(to, usdAmount);
        if (krwAmount > 0) krw.safeTransfer(to, krwAmount);
        emit Withdrawn(usdAmount, krwAmount, to);
    }

    /// @notice Anyone in charge can stop the desk; only the owner can restart it.
    function pause() external {
        if (msg.sender != owner() && msg.sender != operator) revert NotOperator();
        paused = true;
        emit Paused(msg.sender);
    }

    function unpause() external onlyOwner {
        paused = false;
        emit Unpaused(msg.sender);
    }

    /// @notice Re-baseline the drawdown breaker to the current NAV (after reviewing a trip).
    function resetPeak() external onlyOwner {
        peakNavUsd = navUsd();
        emit PeakReset(peakNavUsd);
    }

    // ------------------------------------------------------------------ rate

    /// @notice The agent posts the off-chain KRW/USD reference rate. A single update cannot
    ///         move the rate by more than `maxRateJumpBps`.
    function updateRate(uint256 newRateE18) external {
        if (msg.sender != rateUpdater) revert NotRateUpdater();
        if (newRateE18 == 0) revert InvalidRate();
        uint256 old = refRateE18;
        uint256 diff = newRateE18 > old ? newRateE18 - old : old - newRateE18;
        if (diff * BPS > old * limits.maxRateJumpBps) revert RateJumpTooLarge(old, newRateE18);
        refRateE18 = newRateE18;
        refRateUpdatedAt = uint64(block.timestamp);
        emit RateUpdated(old, newRateE18, msg.sender);
    }

    // ------------------------------------------------------------------ views

    function usdToKrwAtRef(uint256 usdAmount) public view returns (uint256) {
        return Math.mulDiv(usdAmount, refRateE18 * _krwUnit, RATE_UNIT * _usdUnit);
    }

    function krwToUsdAtRef(uint256 krwAmount) public view returns (uint256) {
        return Math.mulDiv(krwAmount, RATE_UNIT * _usdUnit, refRateE18 * _krwUnit);
    }

    /// @notice Desk NAV in USD token units, KRW inventory marked at the reference rate.
    function navUsd() public view returns (uint256) {
        return usd.balanceOf(address(this)) + krwToUsdAtRef(krw.balanceOf(address(this)));
    }

    function remainingDailyUsd() external view returns (uint256) {
        if (uint64(block.timestamp / 1 days) != volumeDay) return limits.dailyCapUsd;
        return limits.dailyCapUsd > volumeUsdToday ? limits.dailyCapUsd - volumeUsdToday : 0;
    }

    /// @notice Lowest `minOut` the deviation guard accepts for a trade of `amountIn`.
    function guardFloor(bool usdToKrw, uint256 amountIn) public view returns (uint256) {
        uint256 refOut = usdToKrw ? usdToKrwAtRef(amountIn) : krwToUsdAtRef(amountIn);
        return Math.mulDiv(refOut, BPS - limits.maxDeviationBps, BPS);
    }

    // ------------------------------------------------------------------ trading (operator)

    /// @notice Desk trade against the venue (used for spread capture and inventory rebalancing).
    function swap(
        bool usdToKrw,
        uint256 amountIn,
        uint256 minOut
    ) external onlyOperator nonReentrant returns (uint256 amountOut) {
        _preTrade(usdToKrw ? amountIn : krwToUsdAtRef(amountIn));
        amountOut = _swap(usdToKrw, amountIn, minOut);
        _postTrade();
    }

    /// @notice Convert `usdIn` of desk inventory to KRW and deliver it to the invoice payee.
    /// @dev The registry only accepts fills for invoices whose HSP payment was attested.
    ///      Large invoices are filled in several slices; each slice obeys every limit.
    function fillInvoice(
        bytes32 id,
        uint256 usdIn,
        uint256 minKrwOut
    ) external onlyOperator nonReentrant returns (uint256 krwOut) {
        _preTrade(usdIn);
        address payee = registry.payeeOf(id);
        krwOut = _swap(true, usdIn, minKrwOut);
        registry.recordFill(id, usdIn, krwOut);
        krw.safeTransfer(payee, krwOut);
        // The USD leg of an invoice arrives through HSP, outside this vault, so the
        // payout is not a trading loss: take it out of the drawdown baseline.
        _reducePeak(usdIn);
        emit InvoiceFilled(id, payee, usdIn, krwOut);
        _postTrade();
    }

    /// @notice Deliver KRW to the invoice payee straight from desk inventory (principal fill).
    /// @dev The agent quotes `krwOut`; the contract bounds it on both sides. It may not be
    ///      worse for the seller than the deviation guard allows, and it may not exceed the
    ///      reference value, so a compromised operator cannot drain inventory by overpaying.
    function fillInvoiceInternal(bytes32 id, uint256 usdIn, uint256 krwOut) external onlyOperator nonReentrant {
        _preTrade(usdIn);
        uint256 refOut = usdToKrwAtRef(usdIn);
        uint256 floor_ = Math.mulDiv(refOut, BPS - limits.maxDeviationBps, BPS);
        if (krwOut < floor_) revert MinOutBelowGuard(krwOut, floor_);
        if (krwOut > refOut) revert AboveReference(krwOut, refOut);

        address payee = registry.payeeOf(id);
        registry.recordFill(id, usdIn, krwOut);
        krw.safeTransfer(payee, krwOut);
        _reducePeak(usdIn);
        emit InvoiceFilled(id, payee, usdIn, krwOut);
        emit InternalFill(id, usdIn, krwOut, refOut);
        _postTrade();
    }

    // ------------------------------------------------------------------ internals

    function _setLimits(Limits memory l) private {
        if (
            l.perTradeCapUsd == 0 ||
            l.dailyCapUsd < l.perTradeCapUsd ||
            l.maxDeviationBps > MAX_DEVIATION_BPS ||
            l.maxRateJumpBps == 0 ||
            l.maxRateJumpBps > MAX_RATE_JUMP_BPS ||
            l.maxDrawdownBps == 0 ||
            l.maxDrawdownBps > MAX_DRAWDOWN_BPS ||
            l.maxRateAge == 0 ||
            l.maxRateAge > MAX_RATE_AGE
        ) revert InvalidLimits();
        limits = l;
        emit LimitsUpdated(l);
    }

    function _reducePeak(uint256 usdValue) private {
        peakNavUsd = peakNavUsd > usdValue ? peakNavUsd - usdValue : 0;
    }

    function _preTrade(uint256 tradeUsd) private {
        if (paused) revert IsPaused();
        uint256 age = block.timestamp - refRateUpdatedAt;
        if (age > limits.maxRateAge) revert StaleRate(age, limits.maxRateAge);
        if (tradeUsd == 0) revert ZeroAmount();
        if (tradeUsd > limits.perTradeCapUsd) revert PerTradeCapExceeded(tradeUsd, limits.perTradeCapUsd);

        uint64 day = uint64(block.timestamp / 1 days);
        if (day != volumeDay) {
            volumeDay = day;
            volumeUsdToday = 0;
        }
        if (volumeUsdToday + tradeUsd > limits.dailyCapUsd) {
            revert DailyCapExceeded(volumeUsdToday, tradeUsd, limits.dailyCapUsd);
        }
        volumeUsdToday += tradeUsd;
    }

    function _swap(bool usdToKrw, uint256 amountIn, uint256 minOut) private returns (uint256 amountOut) {
        if (amountIn == 0) revert ZeroAmount();
        (IERC20 tokenIn, IERC20 tokenOut) = usdToKrw ? (usd, krw) : (krw, usd);

        uint256 refOut = usdToKrw ? usdToKrwAtRef(amountIn) : krwToUsdAtRef(amountIn);
        uint256 floor_ = Math.mulDiv(refOut, BPS - limits.maxDeviationBps, BPS);
        if (minOut < floor_) revert MinOutBelowGuard(minOut, floor_);

        uint256 balanceBefore = tokenOut.balanceOf(address(this));
        tokenIn.forceApprove(address(adapter), amountIn);
        adapter.swap(address(tokenIn), address(tokenOut), amountIn, minOut, address(this));
        tokenIn.forceApprove(address(adapter), 0);

        // Never trust the adapter's return value: measure what actually arrived.
        amountOut = tokenOut.balanceOf(address(this)) - balanceBefore;
        if (amountOut < minOut) revert InsufficientOutput(amountOut, minOut);

        emit Swapped(usdToKrw, amountIn, amountOut, refOut, refRateE18);
    }

    function _postTrade() private {
        uint256 nav = navUsd();
        if (nav >= peakNavUsd) {
            peakNavUsd = nav;
        } else if (nav * BPS < peakNavUsd * (BPS - limits.maxDrawdownBps)) {
            paused = true;
            emit DrawdownBreakerTripped(nav, peakNavUsd);
            emit Paused(address(this));
        }
    }
}
