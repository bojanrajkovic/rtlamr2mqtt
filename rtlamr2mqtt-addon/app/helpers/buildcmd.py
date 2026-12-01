"""
Helper functions for building commands for rtl_tcp and rtlamr
"""

import logging

from helpers.config import is_local_rtltcp_host, split_rtltcp_host

logger = logging.getLogger('rtlamr2mqtt')

# rtlamr picks its center frequency from the protocols it decodes: 912.38 MHz for any
# set that includes R900, 912.6 MHz otherwise. rtlamr processes sharing one dongle must
# use the same frequency. This one is what -msgtype=all uses to decode every protocol.
SHARED_CENTER_FREQUENCY = 912380000


def get_comma_separated_str(key, meters_dict):
    """
    Get a comma-separated string of values for a given key from a meters dictionary.
    """
    values = []
    for meter_id in meters_dict:
        if key in meters_dict[meter_id]:
            values.append(str(meters_dict[meter_id][key]))
    return ','.join(values)


def has_prefix(prefix, args_list):
    """
    Check if any item in args_list starts with prefix.
    """
    return any(arg.startswith(prefix) for arg in args_list)


def partial_match_remove(prefix, args_list):
    """
    Remove items from a list that start with the given prefix.
    Returns a new list (does not modify the original).
    """
    return [arg for arg in args_list if not arg.startswith(prefix)]


def remove_option(flag, args_list):
    """
    Remove a short option and its value, given either as two tokens
    ('-p', '5555') or as one ('-p5555'). Returns (new_list, removed).
    """
    result = []
    removed = False
    skip_value = False
    for arg in args_list:
        if skip_value:
            skip_value = False
        elif arg == flag:
            removed = skip_value = True
        elif arg.startswith(flag):
            removed = True
        else:
            result.append(arg)
    return result, removed


def meters_by_protocol(meters):
    """
    Split a meters dict into one meters dict per protocol, for one rtlamr per protocol.
    """
    groups = {}
    for meter_id, meter in meters.items():
        groups.setdefault(meter['protocol'], {})[meter_id] = meter
    return groups


def build_rtlamr_args(config, meters=None, server=None):
    """
    Build the command line arguments for the rtlamr command.
    Custom parameters can override defaults like -unique.
    meters defaults to every configured meter, and server to rtltcp_host. Pass both
    when several rtlamr processes share rtl_tcp through RtlTcpFanout.
    """
    if meters is None:
        meters = config['meters']

    # Parse custom parameters first so we can check for overrides
    custom_args = []
    if 'rtlamr' in config['custom_parameters']:
        custom_args = config['custom_parameters']['rtlamr'].split()
        custom_args = partial_match_remove('-server', custom_args)

    args = ['-format=json']
    args.append(f'-server={server or config["general"]["rtltcp_host"]}')

    # Add -unique=true only if not overridden by custom parameters
    if not has_prefix('-unique', custom_args):
        args.append('-unique=true')

    args.extend(custom_args)

    if server is not None and not has_prefix('-centerfreq', custom_args):
        args.append(f'-centerfreq={SHARED_CENTER_FREQUENCY}')

    # Meter IDs filter and message types. In listen mode (no meters configured),
    # skip -filterid and use -msgtype=all so rtlamr decodes every supported
    # protocol — without this it defaults to scm-only and misses idm, r900, etc.
    if meters:
        args.append(f'-filterid={",".join(meters.keys())}')
        args.append(f'-msgtype={get_comma_separated_str("protocol", meters)}')
    else:
        args.append('-msgtype=all')

    return args


def build_rtltcp_args(config):
    """
    Build the command line arguments for the rtl_tcp command.
    Custom parameters can override defaults like -s (sample rate).
    Returns None if rtl_tcp host is remote.
    """
    rtltcp_host = config['general']['rtltcp_host']
    if not is_local_rtltcp_host(rtltcp_host):
        return None
    _, port = split_rtltcp_host(rtltcp_host)

    # Parse custom parameters first so we can check for overrides
    custom_args = []
    if 'rtltcp' in config['custom_parameters']:
        custom = config['custom_parameters']['rtltcp']
        if custom:
            custom_args = custom.split()

    # rtlamr connects to rtltcp_host, so rtl_tcp must listen on its port
    custom_args, port_removed = remove_option('-p', custom_args)
    if port_removed:
        logger.warning(
            'Ignoring -p in custom_parameters.rtltcp: set the port in rtltcp_host '
            '(currently %s) instead, so rtlamr connects to the same port',
            config['general']['rtltcp_host'],
        )

    args = []

    # Add -s 2048000 only if not overridden by custom parameters
    if not has_prefix('-s', custom_args):
        args.extend(['-s', '2048000'])

    args.extend(custom_args)

    # Listen on the port rtlamr connects to (rtl_tcp defaults to 1234)
    if port:
        args.extend(['-p', port])

    # Device index
    device_id = config['general']['device_id']
    args.extend(['-d', str(device_id)])

    return args
