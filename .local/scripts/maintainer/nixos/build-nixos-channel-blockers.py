#!/usr/bin/env python

import argparse
import json
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

@dataclass
class NixDerivation:
    attribute_path: str
    drv_path: str
    derivation_system: str
    out_path: str

def log_command(command: list[str]):
    logging.info("Running: {}".format(command))
    return

def parse_cli_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pr", required=True, type=int, help="The nixpks PR number")
    args = parser.parse_args()
    return args

def get_nix_systems() -> list[str]:
    nix_systems = []

    nix_system_command = ["nix", "--extra-experimental-features", "nix-command", "--extra-experimental-features", "flakes", "config", "show", "system"]
    log_command(nix_system_command)
    nix_system_process = subprocess.run(nix_system_command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False)
    if not nix_system_process.stdout:
        logging.error("Could not determine the system of this host")
        sys.exit(1)
    nix_systems.append(nix_system_process.stdout.strip())

    nix_extra_platforms_command = ["nix", "--extra-experimental-features", "nix-command", "--extra-experimental-features", "flakes", "config", "show", "extra-platforms"]
    log_command(nix_extra_platforms_command)
    nix_extra_platforms_process = subprocess.run(nix_extra_platforms_command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False)
    if nix_extra_platforms_process.stdout:
        nix_systems.extend(nix_extra_platforms_process.stdout.strip().split(" "))

    return nix_systems

def get_prepared_nixpkgs_tree(pr_number: int) -> str:
    xdg_cache_home = os.getenv("XDG_CACHE_HOME")
    match xdg_cache_home:
        case "" | None:
            logging.info("`${XDG_CACHE_HOME}` is either unset or empty")
            home = os.getenv("HOME")
            match home:
                case "" | None:
                    logging.error("`${HOME}` is either unset or empty")
                    sys.exit(1)
                case _:
                    xdg_cache_home = "{}/.cache".format(home)
                    return xdg_cache_home
        case _:
            pass
    prepared_nixpkgs_tree = "{}/nixpkgs-review/pr-{}/nixpkgs".format(xdg_cache_home, str(pr_number))
    os.environ["NIX_PATH"] = "nixpkgs={}".format(prepared_nixpkgs_tree)
    return prepared_nixpkgs_tree

def get_nix_derivation_instantiated(prepared_nixpkgs_tree: str, attribute_path: str) -> NixDerivation:
    nix_instantiate_command = ["nix-instantiate", "{}/nixos/release-combined.nix".format(prepared_nixpkgs_tree), "-A", attribute_path]
    log_command(nix_instantiate_command)
    nix_instantiate_process = subprocess.run(nix_instantiate_command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,)
    drv_path = nix_instantiate_process.stdout.strip()
    if not (drv_path.startswith("/nix/store/") and drv_path.endswith(".drv")):
        logging.error("Could not determine the drvPath of attribute path `{}`".format(attribute_path))
        sys.exit(1)

    nix_derivation_show_command = ["nix", "--extra-experimental-features", "nix-command", "--extra-experimental-features", "flakes", "derivation", "show", drv_path]
    log_command(nix_derivation_show_command)
    nix_derivation_show_process = subprocess.run(nix_derivation_show_command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,)
    if not nix_derivation_show_process.stdout:
        logging.error("Could not determine the contents of the derivation '{}' (of attribute path `{}`)".format(drv_path, attribute_path))
        sys.exit(1)

    derivation_contents = json.loads(nix_derivation_show_process.stdout)
    derivation_system = derivation_contents["derivations"][drv_path[11:]]["system"]
    out_path = derivation_contents["derivations"][drv_path[11:]]["outputs"]["out"]["path"]
    nix_derivation_instantiated = NixDerivation(attribute_path, drv_path, derivation_system, out_path)
    return nix_derivation_instantiated

def get_nixos_channel_tested_constituents(prepared_nixpkgs_tree: str, nix_systems: list[str]) -> list[NixDerivation]:
    nixos_channel_tested_constituents_intermediate = []
    nix_build_command = ["nix-build", "{}/nixos/release-combined.nix".format(prepared_nixpkgs_tree), "-A", "tested", "--no-out-link"]
    log_command(nix_build_command)
    nix_build_process = subprocess.run(nix_build_command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,)
    if not nix_build_process.stdout.startswith("/nix/store/"):
        logging.error("Could not determine the constituents of the NixOS channel blockers")
        sys.exit(1)

    with open("{}/nix-support/hydra-aggregate-constituents".format(nix_build_process.stdout.strip()), 'r') as nixos_channel_tested_constituents_file:
        nixos_channel_tested_constituents_file_contents = nixos_channel_tested_constituents_file.read().strip()
        nixos_channel_tested_constituents_intermediate = nixos_channel_tested_constituents_file_contents.split(" ")

        if not nixos_channel_tested_constituents_intermediate:
            logging.error("No constituents of the NixOS channel blockers could be found")
            sys.exit(1)

    nixos_channel_tested_constituents = []
    nixos_channel_tested_constituents_other_systems = []
    for attribute_path in nixos_channel_tested_constituents_intermediate:
        nix_derivation_instantiated = get_nix_derivation_instantiated(prepared_nixpkgs_tree, attribute_path)
        if nix_derivation_instantiated.derivation_system in nix_systems:
            nixos_channel_tested_constituents.append(nix_derivation_instantiated)
        else:
            nixos_channel_tested_constituents_other_systems.append([attribute_path, nix_derivation_instantiated.derivation_system])

    if nixos_channel_tested_constituents_other_systems:
        logging.warning("These attributes will not be built because they cannot be built by this host: {}".format(nixos_channel_tested_constituents_other_systems))

    return nixos_channel_tested_constituents

def main() -> int:
    logging.basicConfig(level=logging.INFO)
    args = parse_cli_arguments()
    prepared_nixpkgs_tree = get_prepared_nixpkgs_tree(args.pr)
    nix_systems = get_nix_systems()
    nixos_channel_tested_constituents = get_nixos_channel_tested_constituents(prepared_nixpkgs_tree, nix_systems)

    nix_build_everything_command = ["nix-build", "--keep-going", "--out-link", "/tmp/gc-roots/result", "--max-jobs", "1"]
    nix_build_everything_command.extend([x.drv_path for x in nixos_channel_tested_constituents])
    log_command(nix_build_everything_command)
    nix_build_everything_process = subprocess.run(nix_build_everything_command, check=False,)

    if nix_build_everything_process.returncode != 0:
        for result_index, nix_derivation_instantiated in enumerate(nixos_channel_tested_constituents):
            if Path(nix_derivation_instantiated.out_path).is_dir():
                nix_build_individually_command = ["nix-build", "--out-link", "/tmp/gc-roots/result-{}".format(str(result_index)), nix_derivation_instantiated.drv_path]
                log_command(nix_build_individually_command)
                nix_build_individually_process = subprocess.run(nix_build_individually_command, check=False,)
                if nix_build_individually_process.returncode != 0:
                    logging.warning("The command to create the GC root for derivation '{}' failed".format(nix_derivation_instantiated.drv_path))
            else:
                logging.warning("The derivation '{}' was not built".format(nix_derivation_instantiated.drv_path))

    return 0

if __name__ == "__main__":
    main()
