import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { devicesAPI, configAPI, healthAPI, schedulerAPI, attentionAPI, personalAPI, accountAPI, modelAPI } from '../services/api';
import { Settings as SettingsIcon, Monitor, Plus, Trash2, RefreshCw, Check, X, Activity, Clock, Bell, Plug, Download } from 'lucide-react';
import ConnectedClientsTab from '../components/ConnectedClientsTab';
import RecoveryCodesPanel from '../components/RecoveryCodesPanel';
import ModelStatusPanel from '../components/ModelStatusPanel';
import EgressPanel from '../components/EgressPanel';
import { DEVELOPER_EVENT, developerEnabled, setDeveloperEnabled } from '../utils/developer';
import { formatDate } from '../utils/dateUtils';

const SYSTEM_SUBTABS = new Set(['config', 'health', 'scheduler']);

const Settings = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const [developer, setDeveloper] = useState(developerEnabled);
  useEffect(() => {
    const sync = () => setDeveloper(developerEnabled());
    window.addEventListener(DEVELOPER_EVENT, sync);
    return () => window.removeEventListener(DEVELOPER_EVENT, sync);
  }, []);
  const rawTab = searchParams.get('tab') || 'clients';
  // System health/scheduler/configuration are developer tools, not
  // user interface (item 24): no tab, no fetch, unless the flag is on.
  const initialTab = SYSTEM_SUBTABS.has(rawTab) || rawTab === 'system'
    ? (developer ? 'system' : 'clients') : rawTab;
  const [activeTab, setActiveTab] = useState(initialTab);
  const [systemView, setSystemView] = useState(SYSTEM_SUBTABS.has(rawTab) ? rawTab : 'health');

  useEffect(() => {
    const param = searchParams.get('tab') || 'clients';
    if (SYSTEM_SUBTABS.has(param) || param === 'system') {
      if (developerEnabled()) {
        setActiveTab('system');
        if (SYSTEM_SUBTABS.has(param)) setSystemView(param);
      } else {
        setActiveTab('clients');
      }
    } else {
      setActiveTab(param);
    }
  }, [searchParams]);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState('');
  const [showAddDevice, setShowAddDevice] = useState(false);
  const [newDeviceName, setNewDeviceName] = useState('');
  const [newDeviceType, setNewDeviceType] = useState('desktop');
  const queryClient = useQueryClient();

  // Devices
  const { data: devices = [], isLoading: devicesLoading } = useQuery({
    queryKey: ['devices'],
    queryFn: devicesAPI.getDevices,
    enabled: activeTab === 'devices',
  });

  const createDeviceMutation = useMutation({
    mutationFn: (device) => devicesAPI.createDevice(device),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['devices'] });
      setShowAddDevice(false);
      setNewDeviceName('');
      setNewDeviceType('desktop');
    },
  });

  const deleteDeviceMutation = useMutation({
    mutationFn: (deviceId) => devicesAPI.deleteDevice(deviceId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    },
  });

  const rotateKeyMutation = useMutation({
    mutationFn: (deviceId) => devicesAPI.rotateKey(deviceId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    },
  });

  // Config
  const { data: config = [], isLoading: configLoading } = useQuery({
    queryKey: ['config'],
    queryFn: configAPI.getConfig,
    enabled: developer && activeTab === 'system' && systemView === 'config',
  });

  // Health
  const { data: health, isLoading: healthLoading, refetch: refetchHealth } = useQuery({
    queryKey: ['health'],
    queryFn: healthAPI.getHealth,
    enabled: developer && activeTab === 'system' && systemView === 'health',
  });

  // Scheduler
  const { data: jobs = [], isLoading: jobsLoading, refetch: refetchJobs } = useQuery({
    queryKey: ['scheduler-jobs'],
    queryFn: schedulerAPI.getJobs,
    enabled: developer && activeTab === 'system' && systemView === 'scheduler',
  });

  const { data: attention, isLoading: attentionLoading } = useQuery({
    queryKey: ['attention-policy'],
    queryFn: attentionAPI.getPolicy,
  });

  const actionPolicy = useQuery({ queryKey: ['note-action-policy'], queryFn: personalAPI.actionPolicy });
  const reminderDefault = useQuery({
    queryKey: ['reminder-default'], queryFn: personalAPI.reminderDefault, enabled: activeTab === 'attention',
  });
  const saveDefault = useMutation({
    mutationFn: (preset) => personalAPI.saveReminderDefault(preset),
    onSuccess: (result) => queryClient.setQueryData(['reminder-default'], result),
  });
  const actionMutation = useMutation({ mutationFn: personalAPI.saveActionPolicy,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['note-action-policy'] }) });
  const modelStatus = useQuery({
    queryKey: ['model-status'],
    queryFn: modelAPI.status,
    enabled: activeTab === 'model',
  });
  const modelRatify = useMutation({
    mutationFn: modelAPI.ratify,
    onSuccess: (result) => queryClient.setQueryData(['model-status'], result),
  });
  const modelSwitch = useMutation({
    mutationFn: ({ lane, enabled }) => modelAPI.switchLane(lane, enabled),
    onSuccess: (result) => queryClient.setQueryData(['model-status'], result),
  });
  // CN egress record: fetched independently so a failure in either
  // panel never hides the other.
  const egress = useQuery({
    queryKey: ['account-egress'],
    queryFn: accountAPI.egress,
    enabled: activeTab === 'model',
  });

  const attentionMutation = useMutation({
    mutationFn: attentionAPI.savePolicy,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['attention-policy'] }),
  });

  const handleAddDevice = () => {
    if (newDeviceName.trim()) {
      createDeviceMutation.mutate({
        name: newDeviceName,
        type: newDeviceType,
      });
    }
  };

  const handleDeleteDevice = (deviceId) => {
    // Using confirm for simplicity; in production, consider a custom modal
    const confirmed = window.confirm('Are you sure you want to delete this device? This action cannot be undone.');
    if (confirmed) {
      deleteDeviceMutation.mutate(deviceId);
    }
  };

  const selectTab = (id) => {
    setActiveTab(id);
    setSearchParams(id === 'clients' ? {} : { tab: id }, { replace: true });
  };

  const handleExportAccount = async () => {
    const password = window.prompt(
      'Confirm your password to export your full LifeLog archive.',
    );
    if (!password) return;
    const passphrase = window.prompt(
      'Choose an export passphrase (12+ characters). The archive is '
      + 'encrypted with it — without it, the export cannot be opened, '
      + 'and LifeLog cannot recover it for you.',
    );
    if (!passphrase || passphrase.length < 12) {
      setExportError('Export passphrase must be at least 12 characters.');
      return;
    }
    const confirmPassphrase = window.prompt('Re-enter the export passphrase.');
    if (confirmPassphrase !== passphrase) {
      setExportError('Export passphrases did not match. Nothing was exported.');
      return;
    }
    setExporting(true);
    setExportError('');
    try {
      const blob = await accountAPI.exportZip(password, passphrase);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `lifelog-export-${new Date().toISOString().slice(0, 10)}.zip.llenc`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setExportError('Could not generate the export archive. Please try again.');
    } finally {
      setExporting(false);
    }
  };

  const tabs = [
    { id: 'clients', name: 'Apps that can see this', icon: Plug },
    { id: 'ownership', name: 'Download your data', icon: Download },
    { id: 'attention', name: 'Attention', icon: Bell },
    { id: 'model', name: 'Model', icon: Activity },
    { id: 'devices', name: 'Phones & devices', icon: Monitor },
    ...(developer ? [{ id: 'system', name: 'System', icon: SettingsIcon }] : []),
  ];

  return (
    <div className="max-w-5xl mx-auto">
      {/* Header */}
      <div className="mb-7">
        <p className="eyebrow">Control & privacy</p>
        <h1 className="page-title mt-1">Settings</h1>
        <p className="page-description">Choose which apps can see your memories, download your backup, or tune notifications.</p>
      </div>

      {/* Tabs */}
      <div className="bg-white rounded-2xl border border-stone-200 shadow-sm mb-6 overflow-hidden">
        <div className="border-b border-stone-200 overflow-x-auto">
          <nav className="flex -mb-px min-w-max">
            {tabs.map((tab) => {
              const Icon = tab.icon;
              return (
                <button
                  key={tab.id}
                  onClick={() => selectTab(tab.id)}
                  className={`flex items-center gap-2 px-5 py-4 border-b-2 font-medium text-sm transition-colors whitespace-nowrap ${
                    activeTab === tab.id
                      ? 'border-teal-800 text-teal-900'
                      : 'border-transparent text-stone-500 hover:text-stone-800 hover:border-stone-300'
                  }`}
                >
                  <Icon size={18} />
                  {tab.name}
                </button>
              );
            })}
          </nav>
        </div>

        <div className="p-6">
          {/* Devices Tab */}
          {activeTab === 'devices' && (
            <div>
              <div className="flex items-center justify-between mb-6">
                <h2 className="text-xl font-semibold text-gray-900">Registered Devices</h2>
                <button
                  onClick={() => setShowAddDevice(!showAddDevice)}
                  className="btn-primary flex items-center gap-2"
                >
                  <Plus size={20} />
                  Add Device
                </button>
              </div>

              {showAddDevice && (
                <div className="bg-teal-50/60 border border-teal-200 rounded-xl p-6 mb-6">
                  <h3 className="text-lg font-semibold text-gray-900 mb-4">Add New Device</h3>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
                    <div>
                      <label className="block text-sm font-medium text-gray-700 mb-2">
                        Device Name
                      </label>
                      <input
                        type="text"
                        value={newDeviceName}
                        onChange={(e) => setNewDeviceName(e.target.value)}
                        placeholder="My Laptop"
                        className="input-field"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-gray-700 mb-2">
                        Device Type
                      </label>
                      <select
                        value={newDeviceType}
                        onChange={(e) => setNewDeviceType(e.target.value)}
                        className="input-field"
                      >
                        <option value="desktop">Desktop</option>
                        <option value="laptop">Laptop</option>
                        <option value="mobile">Mobile</option>
                        <option value="tablet">Tablet</option>
                        <option value="server">Server</option>
                      </select>
                    </div>
                  </div>
                  <div className="flex gap-2">
                    <button
                      onClick={handleAddDevice}
                      disabled={createDeviceMutation.isPending}
                      className="btn-primary"
                    >
                      {createDeviceMutation.isPending ? 'Creating...' : 'Create Device'}
                    </button>
                    <button
                      onClick={() => setShowAddDevice(false)}
                      className="btn-secondary"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}

              {devicesLoading ? (
                <div className="flex items-center justify-center py-12">
                  <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-teal-700"></div>
                </div>
              ) : devices.length === 0 ? (
                <p className="text-gray-500 text-center py-12">No devices registered</p>
              ) : (
                <div className="space-y-4">
                  {devices.map((device) => (
                    <div key={device.id} className="border border-gray-200 rounded-lg p-4">
                      <div className="flex items-start justify-between">
                        <div className="flex items-start gap-3">
                          <div className="w-12 h-12 bg-teal-50 rounded-xl flex items-center justify-center">
                            <Monitor className="text-teal-800" size={22} />
                          </div>
                          <div>
                            <h3 className="font-semibold text-gray-900">{device.name || 'Unnamed Device'}</h3>
                            <p className="text-sm text-gray-500 capitalize">{device.type || 'unknown'}</p>
                            <p className="text-xs text-gray-400 mt-1">ID: {device.id}</p>
                            {device.last_cursor && (
                              <p className="text-xs text-gray-400">
                                Last sync: {formatDate(device.last_cursor, 'MMM d, yyyy · p')}
                              </p>
                            )}
                          </div>
                        </div>
                        <div className="flex gap-2">
                          <button
                            onClick={() => rotateKeyMutation.mutate(device.id)}
                            className="p-2 text-teal-800 hover:bg-teal-50 rounded-lg transition-colors"
                            title="Rotate API Key"
                          >
                            <RefreshCw size={20} />
                          </button>
                          <button
                            onClick={() => handleDeleteDevice(device.id)}
                            className="p-2 text-red-600 hover:bg-red-50 rounded-lg transition-colors"
                            title="Delete Device"
                          >
                            <Trash2 size={20} />
                          </button>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Attention Tab */}
          {activeTab === 'attention' && (
            <div>
              <h2 className="text-xl font-semibold text-stone-900 mb-2">Turning notes into tasks</h2>
              <p className="text-sm text-stone-600 max-w-2xl">
                {(actionPolicy.data?.mode || 'automatic') === 'review'
                  ? 'When a note clearly mentions something you need to do, LifeLog asks you to confirm it in your Inbox first.'
                  : (actionPolicy.data?.mode || 'automatic') === 'off'
                    ? 'Notes stay memories only — LifeLog never turns them into tasks.'
                    : 'When a note clearly mentions something you need to do, it appears in Things to do on its own; rough ideas stay memories.'}
                {' '}LifeLog never sends messages or acts externally without you.
              </p>
              <details className="mb-6 mt-2">
                <summary className="cursor-pointer text-sm text-stone-500 hover:text-stone-800">Change this</summary>
                <div className="flex flex-wrap gap-2 mt-3">
                  {[
                    { value: 'automatic', label: 'Track clear tasks automatically' },
                    { value: 'review', label: 'Ask me first' },
                    { value: 'off', label: 'Memories only' },
                  ].filter((opt) => opt.value !== (actionPolicy.data?.mode || 'automatic')).map((opt) => (
                    <button key={opt.value} type="button" className="btn-secondary text-sm"
                      disabled={actionPolicy.isLoading || actionMutation.isPending}
                      onClick={() => actionMutation.mutate(opt.value)}>{opt.label}</button>
                  ))}
                </div>
              </details>
              {actionMutation.error && <p role="alert" className="text-rose-700">Could not save this setting. Please try again.</p>}
              <div className="mb-7">
                <h3 className="text-sm font-medium text-stone-700">When reminders land</h3>
                {/* No preset list, no prose instructions to maintain
                    (REAUDIT-c7 item 9): timing is learned from how the
                    owner actually responds, and corrected on the
                    reminder itself (too early / too late / never). */}
                {reminderDefault.data?.learned && reminderDefault.data?.learned_applies ? (
                  <p className="text-sm text-stone-600 mt-2 max-w-2xl">
                    From your habits,
                    reminders land {reminderDefault.data.learned.lead_days > 0
                      ? `${reminderDefault.data.learned.lead_days} day(s) before, `
                      : 'the same day, '}
                    around {reminderDefault.data.learned.local_time}. If one
                    lands wrong, tap “Too early” or “Too late” on it and
                    LifeLog adjusts — there is nothing to configure here.
                  </p>
                ) : reminderDefault.data?.preset_chosen ? (
                  <>
                    <p className="text-sm text-stone-600 mt-2 max-w-2xl">
                      You chose a fixed reminder timing earlier, so LifeLog
                      is not learning from your habits. You can hand timing
                      back to learning whenever you like.
                    </p>
                    <button type="button" className="btn-secondary text-sm mt-3"
                      disabled={saveDefault.isPending}
                      onClick={() => saveDefault.mutate('learned')}>
                      Learn from my habits instead
                    </button>
                  </>
                ) : (
                  <p className="text-sm text-stone-600 mt-2 max-w-2xl">
                    Not enough habit observed yet, so reminders use the
                    morning of, around 9 AM. As you snooze, finish, or tap
                    “Too early” / “Too late” on reminders, timing adapts to
                    your actual day — there is nothing to configure here.
                  </p>
                )}
                {(saveDefault.error || reminderDefault.error) && <p role="alert" className="text-sm text-rose-700 mt-2">Couldn’t load how your reminders are timed.</p>}
                {saveDefault.isSuccess && <p role="status" className="text-sm text-teal-800 mt-2">Saved. Reminder timing will learn from your habits.</p>}
              </div>
              <h2 className="text-xl font-semibold text-stone-900 mb-2">Quiet hours &amp; proactive nudges</h2>
              <p className="text-stone-600 mb-6">
                Choose when LifeLog or connected apps like Solace may surface new discoveries.
                Reminders you explicitly set keep their own timing.
              </p>
              {attentionLoading ? (
                <div className="flex items-center justify-center py-12">
                  <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-teal-700"></div>
                </div>
              ) : (
                <div className="space-y-4 max-w-2xl">
                  <p className="text-sm text-stone-600">
                    {attention?.level === 'off'
                      ? 'Updates stay completely quiet. Everything is searchable, but LifeLog and ambient devices will not nudge you.'
                      : attention?.level === 'digest'
                      ? 'Noteworthy updates are gathered into one calm daily summary instead of interrupting you.'
                      : 'Only important, confirmed changes can nudge you. Everything else stays calm and searchable.'}
                  </p>
                  <details>
                    <summary className="cursor-pointer text-sm text-stone-500 hover:text-stone-800">Change this</summary>
                    <div className="flex flex-wrap gap-2 mt-3">
                      {[
                        { value: 'off', label: 'Keep it quiet' },
                        { value: 'digest', label: 'One daily summary' },
                        { value: 'interrupt_for_consequences', label: 'Only important changes' },
                      ].filter((opt) => opt.value !== (attention?.level || 'interrupt_for_consequences')).map((opt) => (
                        <button key={opt.value} type="button" className="btn-secondary text-sm"
                          disabled={attentionMutation.isPending}
                          onClick={() => attentionMutation.mutate({
                            level: opt.value,
                            digest_hour: attention?.digest_hour ?? 18,
                          })}>{opt.label}</button>
                      ))}
                    </div>
                  </details>
                  <p className="text-xs text-stone-400">
                    {attention?.explicit_reminders}
                  </p>
                </div>
              )}
            </div>
          )}

          {activeTab === 'model' && (
            <div className="space-y-10">
              <ModelStatusPanel
                status={modelStatus.data}
                isLoading={modelStatus.isLoading}
                error={modelStatus.error}
                onRatify={(ratified) => modelRatify.mutate(ratified)}
                onSwitchLane={(lane, enabled) => modelSwitch.mutate({ lane, enabled })}
                busy={modelRatify.isPending || modelSwitch.isPending}
              />
              <EgressPanel
                egress={egress.data}
                modelStatus={modelStatus.data}
                isLoading={egress.isLoading}
                error={egress.error}
              />
            </div>
          )}

          {/* Connected Apps Tab */}
          {activeTab === 'clients' && <ConnectedClientsTab />}

          {/* Your Data Tab */}
          {activeTab === 'ownership' && (
            <div className="space-y-6">
              <div>
                <h2 className="text-xl font-semibold text-stone-900">Your Data</h2>
                <p className="text-sm text-stone-600 mt-1 max-w-2xl">
                  Everything you put into LifeLog belongs strictly to you. Download a complete copy
                  of your notes, photos, voice recordings, tasks, and life map anytime—no lock-in, ever.
                </p>
              </div>
              <div className="rounded-2xl border border-stone-200 bg-stone-50/70 p-6 space-y-4">
                <h3 className="text-base font-semibold text-stone-900">Download a complete backup</h3>
                <p className="text-sm text-stone-600">
                  Saves one portable ZIP file containing all of your original uploads, readable notes,
                  conversations, tasks, and personal context.
                </p>
                {exportError && <p role="alert" className="text-xs text-rose-700">{exportError}</p>}
                <div className="flex flex-wrap gap-3">
                  <button
                    type="button"
                    disabled={exporting}
                    onClick={handleExportAccount}
                    className="inline-flex items-center gap-2 rounded-xl bg-teal-800 px-4 py-2.5 text-sm font-medium text-white hover:bg-teal-900 disabled:opacity-50"
                  >
                    <Download size={16} />
                    {exporting ? 'Preparing your download…' : 'Download everything (.zip)'}
                  </button>
                  <Link
                    to="/life-map"
                    className="inline-flex items-center gap-2 rounded-xl border border-stone-300 bg-white px-4 py-2.5 text-sm font-medium text-stone-700 hover:bg-stone-50"
                  >
                    Review your life map
                  </Link>
                </div>
                <details className="text-xs text-stone-500 pt-1">
                  <summary className="cursor-pointer hover:text-stone-800">What’s inside the archive?</summary>
                  <ul className="list-disc pl-5 mt-2 space-y-1">
                    <li>Your life-map notes and active commitments in readable Markdown and JSON</li>
                    <li>Every original note, photo, audio recording, and document you saved</li>
                    <li>Your conversation history and Life Areas</li>
                    <li>Verification checksums (passwords and access keys are never exported)</li>
                  </ul>
                </details>
              </div>
              <RecoveryCodesPanel />
            </div>
          )}

          {/* System Diagnostics (Health, Scheduler, Configuration) */}
          {developer && activeTab === 'system' && (
            <div className="space-y-6">
              <div className="flex flex-wrap gap-2 border-b border-stone-200 pb-4">
                {[
                  { id: 'health', label: 'System Health', icon: <Activity size={15} /> },
                  { id: 'scheduler', label: 'Scheduler', icon: <Clock size={15} /> },
                  { id: 'config', label: 'Configuration', icon: <SettingsIcon size={15} /> },
                ].map(({ id, label, icon }) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setSystemView(id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium ${
                      systemView === id
                        ? 'bg-teal-800 text-white'
                        : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
                    }`}
                  >
                    {icon}
                    {label}
                  </button>
                ))}
              </div>
          {systemView === 'config' && (
            <div>
              <h2 className="text-xl font-semibold text-gray-900 mb-6">System Configuration</h2>
              {configLoading ? (
                <div className="flex items-center justify-center py-12">
                  <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-teal-700"></div>
                </div>
              ) : config.length === 0 ? (
                <p className="text-gray-500 text-center py-12">No configuration items found</p>
              ) : (
                <div className="space-y-4">
                  {config.map((item) => (
                    <div key={item.key} className="border border-gray-200 rounded-lg p-4">
                      <div className="flex items-start justify-between">
                        <div className="flex-1">
                          <h3 className="font-semibold text-gray-900">{item.key}</h3>
                          <p className="text-sm text-gray-600 mt-1">{item.description || 'No description'}</p>
                          <p className="text-sm text-gray-800 mt-2 font-mono bg-gray-50 p-2 rounded">
                            {item.value}
                          </p>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Health Tab */}
          {systemView === 'health' && (
            <div>
              <div className="flex items-center justify-between mb-6">
                <h2 className="text-xl font-semibold text-gray-900">System Health</h2>
                <button
                  onClick={() => refetchHealth()}
                  className="btn-secondary flex items-center gap-2"
                >
                  <RefreshCw size={20} />
                  Refresh
                </button>
              </div>

              {healthLoading ? (
                <div className="flex items-center justify-center py-12">
                  <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-teal-700"></div>
                </div>
              ) : !health ? (
                <p className="text-gray-500 text-center py-12">Unable to fetch health data</p>
              ) : (
                <div className="space-y-4">
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <div className="card">
                      <div className="flex items-center gap-3">
                        <div className={`w-10 h-10 rounded-lg flex items-center justify-center ${
                          health.status === 'healthy' ? 'bg-green-100' : 'bg-red-100'
                        }`}>
                          {health.status === 'healthy' ? (
                            <Check className="text-green-600" size={24} />
                          ) : (
                            <X className="text-red-600" size={24} />
                          )}
                        </div>
                        <div>
                          <p className="text-sm text-gray-600">Status</p>
                          <p className="text-xl font-semibold text-gray-900 capitalize">
                            {health.status || 'Unknown'}
                          </p>
                        </div>
                      </div>
                    </div>

                    <div className="card">
                      <div className="flex items-center gap-3">
                        <div className="w-10 h-10 bg-blue-100 rounded-lg flex items-center justify-center">
                          <Activity className="text-blue-600" size={24} />
                        </div>
                        <div>
                          <p className="text-sm text-gray-600">Version</p>
                          <p className="text-xl font-semibold text-gray-900">
                            {health.version || 'N/A'}
                          </p>
                        </div>
                      </div>
                    </div>

                    <div className="card">
                      <div className="flex items-center gap-3">
                        <div className="w-10 h-10 bg-purple-100 rounded-lg flex items-center justify-center">
                          <SettingsIcon className="text-purple-600" size={24} />
                        </div>
                        <div>
                          <p className="text-sm text-gray-600">Timestamp</p>
                          <p className="text-sm font-medium text-gray-900">
                            {health.timestamp ? formatDate(health.timestamp, 'MMM d, yyyy · p') : 'N/A'}
                          </p>
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="card">
                    <h3 className="text-lg font-semibold text-gray-900 mb-4">Health Details</h3>
                    <pre className="bg-gray-50 p-4 rounded-lg overflow-x-auto text-sm">
                      {JSON.stringify(health, null, 2)}
                    </pre>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Scheduler Tab */}
          {systemView === 'scheduler' && (
            <div>
              <div className="flex items-center justify-between mb-6">
                <h2 className="text-xl font-semibold text-gray-900">Scheduled Jobs</h2>
                <button
                  onClick={() => refetchJobs()}
                  className="btn-secondary flex items-center gap-2"
                >
                  <RefreshCw size={20} />
                  Refresh
                </button>
              </div>

              {jobsLoading ? (
                <div className="flex items-center justify-center py-12">
                  <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-teal-700"></div>
                </div>
              ) : jobs.length === 0 ? (
                <p className="text-gray-500 text-center py-12">No scheduled jobs found</p>
              ) : (
                <div className="space-y-4">
                  {jobs.map((job) => (
                    <div key={job.id} className="border border-stone-200 rounded-xl p-4">
                      <div className="flex items-start justify-between">
                        <div>
                          <h3 className="font-semibold text-gray-900">{job.name}</h3>
                          <p className="text-sm text-gray-600 mt-1">Trigger: {job.trigger}</p>
                          <p className="text-sm text-gray-800 mt-2">
                            Next Run: {job.next_run_time ? formatDate(job.next_run_time, 'MMM d, yyyy · p') : 'Not scheduled'}
                          </p>
                          {job.next_run_time && (
                             <p className="text-xs text-teal-800 mt-1">
                               Starts in {Math.max(0, Math.ceil((new Date(job.next_run_time) - new Date()) / 60000))} minutes
                             </p>
                          )}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
            </div>
          )}
        </div>
      </div>

      {/* The one developer-tools switch (CW): it used to sit in the
          navigation drawer in front of everyone. Off by default;
          turning it on adds the System tab here and the developer
          group in the drawer, turning it off removes both. */}
      <section className="bg-white rounded-2xl border border-stone-200 shadow-sm p-6 mt-6">
        <label className="flex items-start gap-3 cursor-pointer min-h-11">
          <input type="checkbox" className="mt-1 h-5 w-5 shrink-0" checked={developer}
            onChange={event => {
              setDeveloperEnabled(event.target.checked);
              if (!event.target.checked && activeTab === 'system') selectTab('clients');
            }} />
          <span>
            <span className="block font-medium text-stone-900">Developer tools</span>
            <span className="block text-sm text-stone-500 mt-1">
              System health, scheduler, and configuration for whoever runs this
              LifeLog. You do not need these to use it.
            </span>
          </span>
        </label>
      </section>
    </div>
  );
};

export default Settings;
