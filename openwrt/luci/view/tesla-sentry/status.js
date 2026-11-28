'use strict';
'require view';
'require fs';
'require ui';

return view.extend({
	load: function() {
		return Promise.all([
			L.resolveDefault(fs.read('/etc/tesla-sentry.conf'), ''),
			L.resolveDefault(fs.stat('/opt/tesla-sentry/installation.json'), null)
		]);
	},

	render: function(data) {
		var conf = data[0] || '';
		var marker = data[1];
		var installed = Boolean(conf.trim() || marker);
		var port = '8080';
		var m = conf.match(/^TSF_PORT=(\d+)/m);
		if (m) port = m[1];

		var host = window.location.hostname;
		var proto = window.location.protocol === 'https:' ? 'http:' : window.location.protocol;
		var appUrl = proto + '//' + host + ':' + port + '/';
		var wizardUrl = proto + '//' + host + ':8088/';

		var body = E('div', { 'class': 'cbi-map' }, [
			E('h2', {}, 'Tesla Sentry F50'),
			E('div', { 'class': 'cbi-map-descr' },
				'特斯拉虚拟 U 盘、零挂载录像归档、多路 Web 播放器与哨兵告警系统。'),
			E('div', { 'class': 'cbi-section' }, [
				E('div', { 'class': 'cbi-section-node' }, [
					E('div', { 'class': 'cbi-value' }, [
						E('label', { 'class': 'cbi-value-title' }, '运行状态'),
						E('div', { 'class': 'cbi-value-field' }, [
							installed
								? E('span', { 'style': 'color:#197a46;font-weight:600' }, '已初始化并就绪（端口 ' + port + '）')
								: E('span', { 'style': 'color:#9a5b00;font-weight:600' }, '尚未初始化，请打开首次安装向导完成配置')
						])
					]),
					E('div', { 'class': 'cbi-value' }, [
						E('label', { 'class': 'cbi-value-title' }, '快捷入口'),
						E('div', { 'class': 'cbi-value-field' }, [
							installed
								? E('a', { 'class': 'btn cbi-button cbi-button-apply', 'href': appUrl, 'target': '_blank' },
									'打开 Tesla Sentry F50（:' + port + '）')
								: E('a', { 'class': 'btn cbi-button cbi-button-action', 'href': wizardUrl, 'target': '_blank' },
									'打开首次安装向导（:8088）')
						])
					]),
					installed ? '' : E('div', { 'class': 'cbi-value' }, [
						E('label', { 'class': 'cbi-value-title' }, '6 位安装配对码'),
						E('div', { 'class': 'cbi-value-field' },
							'在设备 SSH 中执行 cat /tmp/tsf-setup-token 查看本次安装配对码，然后在安装向导中输入即可开始。')
					])
				])
			])
		]);
		return body;
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
