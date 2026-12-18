// Compare two ways to update the same value.
pragma solidity ^0.8.20;

contract AuditExample {
    uint256 public value;
    event ValueChanged(uint256 newValue);

    function set(uint256 next) external {
        value = next;
        emit ValueChanged(next);
    }

    function setSilently(uint256 next) public {
        value = next;
    }

    function double(uint256 input) external pure returns (uint256) {
        return input * 2;
    }
}
