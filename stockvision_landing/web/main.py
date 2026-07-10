import argparse

from website import create_app


app = create_app()


def parse_args():
    parser = argparse.ArgumentParser(description="Run the StockVision landing app.")
    parser.add_argument(
        "--port",
        type=int,
        default=5000,
        help="Port to listen on inside the container.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    app.run(host="0.0.0.0", port=args.port)
