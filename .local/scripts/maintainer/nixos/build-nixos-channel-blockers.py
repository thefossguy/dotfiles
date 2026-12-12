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
    parser.add_argument("--nixpkgs", type=str, help="Path to nixpkgs")
    args = parser.parse_args()
    return args

def get_host_threads() -> int:
    threads = 0
    if os.cpu_count():
        threads = os.cpu_count()
    if threads == 0:
        logging.error("Could not determine the number of threads")
        sys.exit(1)
    return threads

def get_host_memory() -> int:
    sc_phys_pages = os.sysconf("SC_PHYS_PAGES")
    if not sc_phys_pages:
        logging.error("The value of `SC_PHYS_PAGES` could not be read")
        sys.exit(1)
    if sc_phys_pages == 0:
        logging.error("The value of `SC_PHYS_PAGES` was read as `0`")
        sys.exit(1)

    sc_page_size = os.sysconf("SC_PAGE_SIZE")
    if not sc_page_size:
        logging.error("The value of `SC_PAGE_SIZE` could not be read")
        sys.exit(1)
    if sc_page_size == 0:
        logging.error("The value of `SC_PAGE_SIZE` was read as `0`")
        sys.exit(1)

    memory = sc_phys_pages * sc_page_size
    memory_in_mib = memory / 1024 / 1024
    if memory_in_mib < 4095:
        logging.error("Memory is less than 4GiB")
        sys.exit(1)

    return memory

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

def get_prepared_nixpkgs_tree(args: argparse.Namespace, pr_number: int) -> str:
    if args.nixpkgs:
        return args.nixpkgs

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
        case _:
            pass
    prepared_nixpkgs_tree = "{}/nixpkgs-review/pr-{}/nixpkgs".format(xdg_cache_home, str(pr_number))
    os.environ["NIX_PATH"] = "nixpkgs={}".format(prepared_nixpkgs_tree)
    return prepared_nixpkgs_tree

def get_nixos_channel_tested_constituents(prepared_nixpkgs_tree: str, nix_systems: list[str], workers: int, max_memory_size: int) -> list[NixDerivation]:
    nix_eval_jobs_command = ["nix", "--extra-experimental-features", "flakes", "--extra-experimental-features", "nix-command", "run", "github:nixos/nixpkgs?ref=nixos-unstable-small#nix-eval-jobs", "--", "--workers", str(workers), "--max-memory-size", str(max_memory_size), "--argstr", "nixpkgs", prepared_nixpkgs_tree, "--expr",
        """
        { nixpkgs }:
        let
          lib = import "${nixpkgs}/lib";
          nixosReleaseCombined = import "${nixpkgs}/nixos/release-combined.nix" {};
        in
          builtins.listToAttrs (
            builtins.map (p: {
              name = p;
              value = lib.attrsets.getAttrFromPath (lib.strings.splitString "." p) nixosReleaseCombined;
            }) nixosReleaseCombined.tested.constituents
          )
        """
    ]
    log_command(nix_eval_jobs_command)
    nix_eval_jobs_process = subprocess.run(nix_eval_jobs_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,)
    if not nix_eval_jobs_process.stdout:
        logging.error("Could not determine the constituents of the NixOS channel blockers\n{}".format(nix_eval_jobs_process.stderr))
        sys.exit(1)

    nixos_channel_tested_constituents = []
    nixos_channel_tested_constituents_other_systems = []
    for derivation_info_line in nix_eval_jobs_process.stdout.splitlines():
        derivation_info = json.loads(derivation_info_line)
        nix_derivation_instantiated = NixDerivation(derivation_info["attr"][1:-1], derivation_info["drvPath"], derivation_info["system"], derivation_info["outputs"]["out"])
        if nix_derivation_instantiated.derivation_system in nix_systems:
            nixos_channel_tested_constituents.append(nix_derivation_instantiated)
        else:
            nixos_channel_tested_constituents_other_systems.append(nix_derivation_instantiated)

    if nixos_channel_tested_constituents_other_systems:
        logging.warning("These attributes will not be built because they cannot be built by this host: {}".format(nixos_channel_tested_constituents_other_systems))

    if not nixos_channel_tested_constituents:
        logging.error("No attributes could be found which could be built on this host")
        sys.exit(1)

    return nixos_channel_tested_constituents

def main() -> int:
    logging.basicConfig(level=logging.INFO)
    args = parse_cli_arguments()
    prepared_nixpkgs_tree = get_prepared_nixpkgs_tree(args.pr)
    nix_systems = get_nix_systems()
    workers = get_host_threads() * 2
    max_memory_size = get_host_memory() / 2
    nixos_channel_tested_constituents = get_nixos_channel_tested_constituents(prepared_nixpkgs_tree, nix_systems, workers, max_memory_size)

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
                logging.warning("The derivation '{}' failed to build".format(nix_derivation_instantiated.drv_path))

    return 0

if __name__ == "__main__":
    main()
