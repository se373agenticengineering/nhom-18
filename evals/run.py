"""Chạy toàn bộ eval: python -m evals.run --all"""
import argparse


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--uc", help="Chỉ chạy một UC, ví dụ UC-02")
    args = parser.parse_args()
    raise NotImplementedError("TODO: seed → chạy case trong evals/cases → ghi evals/results/*.json")


if __name__ == "__main__":
    main()
