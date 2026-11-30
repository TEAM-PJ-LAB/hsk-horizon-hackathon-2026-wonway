// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice Subset of the HSK Chain KYC soul-bound token used by WonWay.
/// @dev See "HashKey Chain KYC Integration" in the official HSK Chain docs.
interface IKycSBT {
    /// @return isValid whether `account` holds an approved KYC token
    /// @return level   KYC level (0 NONE, 1 BASIC, 2 ADVANCED, 3 PREMIUM, 4 ULTIMATE)
    function isHuman(address account) external view returns (bool isValid, uint8 level);
}
