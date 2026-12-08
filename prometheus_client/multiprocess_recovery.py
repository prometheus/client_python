import argparse

from .multiprocess import retry_failed_compactions


def main():
    parser = argparse.ArgumentParser(description='Retry compaction of retired Prometheus metrics.')
    parser.add_argument('path', nargs='?', help='Metrics directory. Defaults to PROMETHEUS_MULTIPROC_DIR.')
    args = parser.parse_args()
    print(f'Compacted {retry_failed_compactions(args.path)} retired metric files')


if __name__ == '__main__':
    main()
