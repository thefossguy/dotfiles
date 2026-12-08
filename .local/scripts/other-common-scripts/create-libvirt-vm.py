#!/usr/bin/env python

import argparse
import logging
import subprocess
import sys

def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()

    parser.add_argument("--mac-addr-crumb", required=True, action="store", type=str, help="The last two hex digits of a MAC address",)
    parser.add_argument("--mem-mib", required=True, action="store", type=int, help="The memory allocated to the VM, in MiB (1024M = 1G)",)
    parser.add_argument("--name", required=True, action="store", type=str, help="The name of the VM",)
    parser.add_argument("--vcpus", required=True, action="store", type=int, help="Number of vCPUs being allocated to the VM",)

    qemu_connection_group = parser.add_mutually_exclusive_group(required=True)
    qemu_connection_group.add_argument("--qemu-user-session", action="store_true", type=bool, help="Use the user libvirt session",)
    qemu_connection_group.add_argument("--qemu-system-session", action="store_true", type=bool, help="Use the system libvirt session",)

    cdrom_disk_group = parser.add_mutually_exclusive_group(required=True)
    cdrom_disk_group.add_argument("--cdrom", action="store", type=str, help="Path to a CD-ROM from which to boot",)
    cdrom_disk_group.add_argument("--disk", action="store", type=str, help="The path to the VM disk",)

    parser.add_argument("--autostart", action="store_true", type=bool, help="Whether to autostart the VM",)
    parser.add_argument("--bridge-name", action="store", type=str, default="virbr0", help="Name of the virtual bridge to use",)
    parser.add_argument("--disk-bus", action="store", type=str, default="virtio", help="The bus of the disk",)
    parser.add_argument("--disk-format", action="store", type=str, default="qcow2", help="The format of the disk",)
    parser.add_argument("--disk-serial", action="store", type=str, default="deadbeef", help="The serial number of the disk",)
    parser.add_argument("--disk-size-mib", action="store", type=int, default=(1024*64), help="The disk size allocated to the VM, in MiB (1024M = 1G)",)
    parser.add_argument("--extra-args", action="append", type=list[str], help="Extra arguments to be passed to QEMU",)
    parser.add_argument("--graphics", action="store_true", type=bool, help="Configure VM to not use any graphics",)
    parser.add_argument("--os-variant", action="store", type=str, help="The variant of the OS",)

    args = parser.parse_args()
    return args


def verify_configuration(args: argparse.Namespace) -> int:
    with ("/proc/net/dev", 'r') as proc_net_dev_f:
        found_net_dev = False
        for line in proc_net_dev_f.read().splitlines():
            net_dev = line.strip().split(':')[0]
            if net_dev == args.bridge_name:
                found_net_dev = True
                break
        if not found_net_dev:
            logging.error("The network device '{}' could not be found".format(args.bridge_name))
            sys.exit(1)

    if not args.os_variant:
        logging.error("--os-variant was not provided; `virt-install --osinfo list` has valid options")
        sys.exit(1)

    return 0


def main() -> int:
    args = parse_arguments()

    virt_install_disk_arg = "size={},bus={},format={},serial={}".format(args.cdrom, args.disk_bus, args.disk_format, args.disk_serial)
    if args.disk:
        virt_install_disk_arg = "{},{}".format(args.disk, virt_install_disk_arg)

    cdrom_args = ["--cdrom", args.cdrom,] if args.cdrom else []

    autostart_args = []
    if args.autostart:
        autostart_args.append("--autostart")

    virt_install_command = [ "virt-install",
        "--connect", "qemu:///session" if args.qemu_user_session else "qemu:///system",
        "--name", args.name,
        "--vcpus", args.vcpus,
        "--memory", args.memory_mib,
        "--virt-type", "kvm",
        "--boot", "uefi",
        "--boot", "firmware=efi,firmware.feature0.enabled=no,firmware.feature0.name=secure-boot",
        "--os-variant", args.os_variant,
        "--network", "bridge={},mac={}:{}".format(args.mac_addr_crumb, args.mac_prefix, args.bridge_name),
        "--graphics", "spice" if args.graphics else "none",
        "--disk", virt_install_disk_arg,
    ] + cdrom_args + autostart_args + args.extra_args

    virt_install_process = subprocess.run(virt_install_command, stdout=sys.stdout, stderr=sys.stderr, check=False,)
    return virt_install_process.returncode


if __name__ == "__main__":
    sys.exit(main())
