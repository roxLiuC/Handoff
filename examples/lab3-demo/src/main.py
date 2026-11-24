"""Sample Python script for the Handoff Lab 3 example project."""


def compute_average(values: list[float]) -> float:
    """Return the arithmetic mean of a non-empty list of numbers."""
    if not values:
        raise ValueError("values must not be empty")
    return sum(values) / len(values)


if __name__ == "__main__":
    sample = [85.0, 92.5, 88.0]
    print(f"Average score: {compute_average(sample):.2f}")
