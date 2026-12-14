"""Run one agent:  python -m hftsim.agents <name>     (names: python -m hftsim.agents --list)"""
import sys

from hftsim.agents import hft, retail

REGISTRY = {cls.name: cls for cls in retail.AGENTS + hft.AGENTS}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in REGISTRY:
        print("usage: python -m hftsim.agents <name>\nagents:")
        for n, c in REGISTRY.items():
            print(f"  {n:<12} [{c.kind:6}] {c.desc}")
        sys.exit(0 if len(sys.argv) == 2 and sys.argv[1] == "--list" else 1)
    REGISTRY[sys.argv[1]]().run()


if __name__ == "__main__":
    main()
