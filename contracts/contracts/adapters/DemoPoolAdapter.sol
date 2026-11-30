// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ISwapAdapter} from "../interfaces/ISwapAdapter.sol";
import {DemoPool} from "../DemoPool.sol";

/// @notice Routes FxDesk swaps through a DemoPool.
contract DemoPoolAdapter is ISwapAdapter {
    using SafeERC20 for IERC20;

    DemoPool public immutable pool;

    error PairMismatch();

    constructor(address pool_) {
        pool = DemoPool(pool_);
    }

    function swap(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minOut,
        address recipient
    ) external override returns (uint256 amountOut) {
        address t0 = address(pool.token0());
        address t1 = address(pool.token1());
        bool ok = (tokenIn == t0 && tokenOut == t1) || (tokenIn == t1 && tokenOut == t0);
        if (!ok) revert PairMismatch();

        IERC20(tokenIn).safeTransferFrom(msg.sender, address(this), amountIn);
        IERC20(tokenIn).forceApprove(address(pool), amountIn);
        amountOut = pool.swap(tokenIn, amountIn, minOut, recipient);
    }
}
