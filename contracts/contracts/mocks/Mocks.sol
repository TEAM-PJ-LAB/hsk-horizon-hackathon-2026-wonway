// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {IKycSBT} from "../interfaces/IKycSBT.sol";
import {ISwapAdapter} from "../interfaces/ISwapAdapter.sol";
import {ISwapRouter02} from "../adapters/UniV3Adapter.sol";
import {DemoPool} from "../DemoPool.sol";

/// @notice Test double for the HSK Chain KYC SBT.
contract MockKycSBT is IKycSBT {
    mapping(address => uint8) public levelOf;

    function setLevel(address account, uint8 level) external {
        levelOf[account] = level;
    }

    function isHuman(address account) external view override returns (bool, uint8) {
        uint8 level = levelOf[account];
        return (level > 0, level);
    }
}

/// @notice Test double exposing the SwapRouter02 ABI on top of a DemoPool.
contract MockSwapRouter02 is ISwapRouter02 {
    using SafeERC20 for IERC20;

    DemoPool public immutable pool;
    uint24 public lastFee;

    constructor(address pool_) {
        pool = DemoPool(pool_);
    }

    function exactInputSingle(ExactInputSingleParams calldata p) external payable override returns (uint256 out) {
        lastFee = p.fee;
        IERC20(p.tokenIn).safeTransferFrom(msg.sender, address(this), p.amountIn);
        IERC20(p.tokenIn).forceApprove(address(pool), p.amountIn);
        out = pool.swap(p.tokenIn, p.amountIn, p.amountOutMinimum, p.recipient);
    }
}

/// @notice Malicious/buggy adapter: reports success but delivers 1 unit less than `minOut`.
contract ShortChangeAdapter is ISwapAdapter {
    using SafeERC20 for IERC20;

    function swap(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minOut,
        address recipient
    ) external override returns (uint256) {
        IERC20(tokenIn).safeTransferFrom(msg.sender, address(this), amountIn);
        IERC20(tokenOut).safeTransfer(recipient, minOut - 1);
        return minOut;
    }
}
