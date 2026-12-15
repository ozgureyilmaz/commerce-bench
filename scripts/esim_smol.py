"""Exercise all three eSIM gates inside one offline, disposable smol microVM."""
import argparse
from pathlib import Path
from smol import ConnectOptions, Machine, MachineConfig, ResourceSpec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Docker save of the local Bayline world")
    args = parser.parse_args()
    tasks = ["buy-japan-esim", "verify-japan-esim", "buy-esim-with-fees"]
    config = MachineConfig(image=str(args.archive.resolve()), resources=ResourceSpec(
        cpus=2, memory_mb=1024, network=False))
    with Machine.create(config, ConnectOptions(target="local")) as vm:
        for task in tasks:
            vm.write_file(f"/tmp/{task}.yaml", (Path("scenarios") / f"{task}.yaml").read_bytes())
        cmd = ["python", "-m", "bayline.local_gate", *(f"/tmp/{task}.yaml" for task in tasks)]
        result = vm.exec(cmd)
        if result.exit_code:
            print(result.stderr[-1800:])
        result.assert_success()
        print(result.stdout)


if __name__ == "__main__":
    main()
