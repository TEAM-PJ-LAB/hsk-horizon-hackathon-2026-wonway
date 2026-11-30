// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice Thin venue abstraction so FxDesk never depends on one DEX ABI.
/// @dev The adapter pulls `amountIn` of `tokenIn` from msg.sender (allowance required)
///      and must deliver at least `minOut` of `tokenOut` to `recipient`.
interface ISwapAdapter {
    function swap(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minOut,
        address recipient
    ) external returns (uint256 amountOut);
}
