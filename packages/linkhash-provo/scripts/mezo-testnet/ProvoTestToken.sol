// SPDX-License-Identifier: MIT
// A test token for Provo's local x402 tests on Mezo testnet (no real value).
// 18 decimals and EIP-2612 permits, like Mezo's mUSD, so x402 pays it through
// Permit2 with the gasless approval. The whole supply goes to the payer.
pragma solidity 0.8.38;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {ERC20Permit} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Permit.sol";

contract ProvoTestToken is ERC20, ERC20Permit {
    constructor(address holder, uint256 supply) ERC20("Provo Test USD", "PTUSD") ERC20Permit("Provo Test USD") {
        _mint(holder, supply);
    }
}
