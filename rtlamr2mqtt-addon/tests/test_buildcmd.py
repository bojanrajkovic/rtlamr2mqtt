import pytest
from helpers.buildcmd import build_rtlamr_args, build_rtltcp_args, meters_by_protocol


class TestBuildRtlamrArgs:
    def test_basic_args(self, sample_config):
        args = build_rtlamr_args(sample_config)
        assert '-format=json' in args
        assert '-server=127.0.0.1:1234' in args

    def test_default_unique(self, sample_config):
        """When no custom rtlamr params, -unique=true is added by default."""
        sample_config['custom_parameters']['rtlamr'] = ''
        args = build_rtlamr_args(sample_config)
        assert '-unique=true' in args

    def test_custom_unique_overrides_default(self, sample_config):
        """Custom -unique=false should replace the default -unique=true."""
        sample_config['custom_parameters']['rtlamr'] = '-unique=false'
        args = build_rtlamr_args(sample_config)
        assert '-unique=false' in args
        assert '-unique=true' not in args

    def test_filter_ids(self, sample_config):
        args = build_rtlamr_args(sample_config)
        filterid_args = [a for a in args if a.startswith('-filterid=')]
        assert len(filterid_args) == 1
        ids = filterid_args[0].split('=')[1].split(',')
        assert '33333333' in ids
        assert '22222222' in ids

    def test_msg_types(self, sample_config):
        args = build_rtlamr_args(sample_config)
        msgtype_args = [a for a in args if a.startswith('-msgtype=')]
        assert len(msgtype_args) == 1
        types = msgtype_args[0].split('=')[1].split(',')
        assert 'scm+' in types
        assert 'r900' in types

    def test_custom_parameters_merged(self, sample_config):
        sample_config['custom_parameters']['rtlamr'] = '-unique=false -duration=30m'
        args = build_rtlamr_args(sample_config)
        assert '-unique=false' in args
        assert '-duration=30m' in args

    def test_custom_server_param_removed(self, sample_config):
        sample_config['custom_parameters']['rtlamr'] = '-server=bad:5555 -unique=true'
        args = build_rtlamr_args(sample_config)
        server_args = [a for a in args if a.startswith('-server=')]
        assert len(server_args) == 1
        assert server_args[0] == '-server=127.0.0.1:1234'


class TestBuildRtlamrArgsListenMode:
    def test_no_filterid_when_no_meters(self, sample_config):
        sample_config['meters'] = {}
        args = build_rtlamr_args(sample_config)
        assert not any(a.startswith('-filterid=') for a in args)

    def test_msgtype_all_when_no_meters(self, sample_config):
        """Listen mode must use -msgtype=all so rtlamr decodes every protocol,
        not just the SCM default."""
        sample_config['meters'] = {}
        args = build_rtlamr_args(sample_config)
        msgtype_args = [a for a in args if a.startswith('-msgtype=')]
        assert msgtype_args == ['-msgtype=all']

    def test_format_and_server_still_present_in_listen_mode(self, sample_config):
        sample_config['meters'] = {}
        args = build_rtlamr_args(sample_config)
        assert '-format=json' in args
        assert '-server=127.0.0.1:1234' in args


class TestBuildRtltcpArgs:
    def test_local_basic(self, sample_config):
        args = build_rtltcp_args(sample_config)
        assert args is not None
        assert '-d' in args
        assert '0' in args

    def test_default_sample_rate(self, sample_config):
        """When no custom rtltcp params, -s 2048000 is added by default."""
        sample_config['custom_parameters']['rtltcp'] = ''
        args = build_rtltcp_args(sample_config)
        assert '-s' in args
        assert '2048000' in args

    def test_custom_sample_rate_overrides_default(self, sample_config):
        """Custom -s value should replace the default -s 2048000."""
        sample_config['custom_parameters']['rtltcp'] = '-s 1024000'
        args = build_rtltcp_args(sample_config)
        assert '-s' in args
        assert '1024000' in args
        assert '2048000' not in args

    def test_local_custom_device(self, sample_config):
        sample_config['general']['device_id'] = 2
        args = build_rtltcp_args(sample_config)
        assert '-d' in args
        assert '2' in args

    def test_port_from_rtltcp_host(self, sample_config):
        """rtl_tcp must listen on the port rtlamr is told to connect to."""
        sample_config['general']['rtltcp_host'] = '127.0.0.1:1235'
        args = build_rtltcp_args(sample_config)
        assert args[args.index('-p') + 1] == '1235'

    def test_no_port_in_rtltcp_host_uses_rtltcp_default(self, sample_config):
        sample_config['general']['rtltcp_host'] = 'localhost'
        args = build_rtltcp_args(sample_config)
        assert '-p' not in args

    @pytest.mark.parametrize('custom', ['-p 5555 -g 40', '-p5555 -g 40'])
    def test_custom_port_parameter_dropped(self, sample_config, caplog, custom):
        """rtlamr connects to rtltcp_host, so rtl_tcp must listen on its port."""
        sample_config['general']['rtltcp_host'] = '127.0.0.1:1235'
        sample_config['custom_parameters']['rtltcp'] = custom
        args = build_rtltcp_args(sample_config)
        assert args.count('-p') == 1
        assert args[args.index('-p') + 1] == '1235'
        assert '5555' not in args and '-p5555' not in args
        assert args[args.index('-g') + 1] == '40'
        assert 'rtltcp_host' in caplog.text

    def test_remote_returns_none(self, sample_config):
        sample_config['general']['rtltcp_host'] = '192.168.1.100:1234'
        args = build_rtltcp_args(sample_config)
        assert args is None

    def test_custom_parameters_split(self, sample_config):
        """Custom parameters should be split into individual tokens."""
        sample_config['custom_parameters']['rtltcp'] = '-s 1024000 -g 40'
        args = build_rtltcp_args(sample_config)
        assert '-s' in args
        assert '1024000' in args
        assert '-g' in args
        assert '40' in args

    def test_args_are_separate_tokens(self, sample_config):
        """Each argument must be a separate token for create_subprocess_exec."""
        args = build_rtltcp_args(sample_config)
        # No element should contain a space
        for arg in args:
            assert ' ' not in arg, f"Argument '{arg}' contains a space — will break subprocess exec"


class TestOneRtlamrPerProtocol:
    def test_meters_are_grouped_by_protocol(self, sample_config):
        sample_config['meters']['44444444'] = {'id': 44444444, 'protocol': 'scm+'}
        groups = meters_by_protocol(sample_config['meters'])
        assert {p: sorted(m) for p, m in groups.items()} == {
            'scm+': ['33333333', '44444444'],
            'r900': ['22222222'],
        }

    def test_a_group_filters_on_its_own_meters_and_protocol(self, sample_config):
        r900 = meters_by_protocol(sample_config['meters'])['r900']
        args = build_rtlamr_args(sample_config, meters=r900, server='127.0.0.1:1235')
        assert '-filterid=22222222' in args
        assert '-msgtype=r900' in args
        assert '-server=127.0.0.1:1235' in args
        assert '-server=127.0.0.1:1234' not in args

    def test_shared_rtl_tcp_means_one_center_frequency(self, sample_config):
        # rtlamr tunes per protocol (R900 to 912.38 MHz, IDM and SCM+ to 912.6 MHz);
        # processes sharing a dongle would retune it against each other
        groups = meters_by_protocol(sample_config['meters'])
        for meters in groups.values():
            args = build_rtlamr_args(sample_config, meters=meters, server='127.0.0.1:1235')
            assert '-centerfreq=912380000' in args

    def test_a_custom_center_frequency_wins(self, sample_config):
        sample_config['custom_parameters']['rtlamr'] = '-centerfreq=915000000'
        r900 = meters_by_protocol(sample_config['meters'])['r900']
        args = build_rtlamr_args(sample_config, meters=r900, server='127.0.0.1:1235')
        assert [a for a in args if a.startswith('-centerfreq')] == ['-centerfreq=915000000']

    def test_a_single_rtlamr_picks_its_own_frequency(self, sample_config):
        assert not any(a.startswith('-centerfreq') for a in build_rtlamr_args(sample_config))
