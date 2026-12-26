import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { devicesAPI, analyticsAPI, pairingAPI } from '../services/api';
import { Monitor, Laptop, Smartphone, Tablet, Server, Plus, Trash2, RefreshCw, Activity, AlertCircle } from 'lucide-react';

const deviceIcons = {
  desktop: Monitor,
  laptop: Laptop,
  mobile: Smartphone,
  tablet: Tablet,
  server: Server,
};

const Devices = () => {
  const [showAddDevice, setShowAddDevice] = useState(false);
  const [pairing, setPairing] = useState(null);
  const [pairingError, setPairingError] = useState('');
  const [newDeviceName, setNewDeviceName] = useState('');
  const [newDeviceType, setNewDeviceType] = useState('desktop');
  const queryClient = useQueryClient();

  // Devices
  const { data: devices = [], isLoading: devicesLoading } = useQuery({
    queryKey: ['devices'],
    queryFn: devicesAPI.getDevices,
  });

  // Collector stats
  const { data: collectorStats = [], isLoading: statsLoading } = useQuery({
    queryKey: ['collector-stats'],
    queryFn: analyticsAPI.getCollectorStats,
  });

  const createDeviceMutation = useMutation({
    mutationFn: (device) => devicesAPI.createDevice(device),
    onSuccess: () => {
      queryClient.invalidateQueries(['devices']);
      queryClient.invalidateQueries(['collector-stats']);
      setShowAddDevice(false);
      setNewDeviceName('');
      setNewDeviceType('desktop');
    },
  });

  const deleteDeviceMutation = useMutation({
    mutationFn: (deviceId) => devicesAPI.deleteDevice(deviceId),
    onSuccess: () => {
      queryClient.invalidateQueries(['devices']);
      queryClient.invalidateQueries(['collector-stats']);
    },
  });

  const rotateKeyMutation = useMutation({
    mutationFn: (deviceId) => devicesAPI.rotateKey(deviceId),
    onSuccess: () => {
      queryClient.invalidateQueries(['devices']);
    },
  });

  const handleAddDevice = () => {
    if (newDeviceName.trim()) {
      const id = newDeviceName
        .toLowerCase()
        .replace(/[^a-z0-9-]/g, '-')
        .replace(/-+/g, '-')
        .replace(/^-|-$/g, '')
        || `device-${Date.now()}`;
      createDeviceMutation.mutate({
        id,
        name: newDeviceName,
        device_type: newDeviceType,
      });
    }
  };

  const pairingStatus = useQuery({
    queryKey: ['pairing', pairing?.session_id],
    queryFn: () => pairingAPI.status(pairing.session_id),
    enabled: Boolean(pairing?.session_id),
    refetchInterval: query => ['redeemed', 'expired', 'revoked'].includes(query.state.data?.status) ? false : 2000,
  });
  const startPairing = useMutation({
    mutationFn: () => pairingAPI.create({ origin: window.location.origin, device_kind: 'phone' }),
    onSuccess: value => { setPairing(value); setPairingError(''); },
    onError: e => setPairingError(e.response?.data?.detail || e.message),
  });
  const approvePairing = useMutation({
    mutationFn: () => pairingAPI.approve(pairing.session_id, pairingStatus.data.sas),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['pairing', pairing.session_id] });
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    },
    onError: e => setPairingError(e.response?.data?.detail || e.message),
  });

  const handleDeleteDevice = (deviceId) => {
    // Using confirm for simplicity; in production, consider a custom modal
    const confirmed = window.confirm('Are you sure you want to delete this device? This action cannot be undone.');
    if (confirmed) {
      deleteDeviceMutation.mutate(deviceId);
    }
  };

  // Merge device and collector stats
  const enrichedDevices = devices.map(device => {
    const stats = collectorStats.find(s => s.device_id === device.id);
    return {
      ...device,
      collectors_count: stats?.collectors_count || 0,
      recent_activity: stats?.recent_activity || false,
    };
  });

  const isLoading = devicesLoading || statsLoading;

  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-96">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600"></div>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto">
      {/* Header */}
      <div className="mb-8">
        <h1 className="text-3xl font-bold text-gray-900 mb-2">Devices</h1>
        <p className="text-gray-600">Pair phones and clocks; revoke any of them instantly.</p>
      </div>

      {/* Pairing first: no server URL, username, password, or device key
          is ever typed (megaloop K). The QR payload below is what a phone
          camera scans; the 6-digit code is the fallback. */}
      <section aria-label="Pair a device" className="card mb-6 border border-teal-200">
        <h2 className="text-lg font-semibold text-gray-900">Add a device</h2>
        <p className="text-sm text-gray-600 mt-1">
          Scan with the new device, check the codes match, approve here. Done in
          under a minute — nothing to type on the new device.
        </p>
        {!pairing ? (
          <button className="btn-primary flex items-center gap-2 mt-4"
            disabled={startPairing.isPending} onClick={() => startPairing.mutate()}>
            <Plus size={20} /> {startPairing.isPending ? 'Making a code…' : 'Pair a device'}
          </button>
        ) : (
          <div className="mt-4 space-y-3">
            <p className="text-sm text-gray-600">{pairing.scope_copy}</p>
            <p className="text-4xl font-bold tracking-[0.3em] text-teal-900" aria-label="Pairing code">{pairing.short_code}</p>
            <details className="text-xs text-gray-500">
              <summary className="cursor-pointer">QR payload (for camera pairing)</summary>
              <code className="block break-all mt-2 rounded bg-stone-50 p-2">{pairing.qr_payload}</code>
            </details>
            {pairingStatus.data?.status === 'pending' && <p role="status" className="text-sm text-stone-600">Waiting for the new device to scan… codes expire in 5 minutes.</p>}
            {pairingStatus.data?.status === 'claimed' && (
              <div className="rounded-xl bg-teal-50 border border-teal-200 p-4 space-y-2">
                <p className="font-medium">{pairingStatus.data.device_name} wants to pair.</p>
                <p className="text-sm text-stone-600">
                  It shows the code <span className="font-bold tracking-widest">{pairingStatus.data.sas}</span>.
                  Approve only if the new device shows the same code. {pairingStatus.data.scope_copy}
                </p>
                <button className="btn-primary" disabled={approvePairing.isPending}
                  onClick={() => approvePairing.mutate()}>
                  Codes match — pair it
                </button>
              </div>
            )}
            {pairingStatus.data?.status === 'approved' && <p role="status" className="text-sm text-teal-800">Approved — the device is finishing setup.</p>}
            {pairingStatus.data?.status === 'redeemed' && <p role="status" className="text-sm text-teal-800">Paired. It can capture right away.</p>}
            {pairingStatus.data?.status === 'expired' && <p role="alert" className="text-sm text-amber-800">That code expired. <button className="underline" onClick={() => setPairing(null)}>Make a new one</button></p>}
          </div>
        )}
        {pairingError && <p role="alert" className="text-sm text-red-600 mt-3">{pairingError}</p>}
        <details className="mt-5">
          <summary className="cursor-pointer text-sm text-stone-500">Manual device (developer)</summary>
          <button onClick={() => setShowAddDevice(!showAddDevice)} className="btn-secondary mt-3">
            {showAddDevice ? 'Hide manual form' : 'Create a device by hand'}
          </button>
        </details>
      </section>

      {/* Add Device Form */}
      {showAddDevice && (
        <div className="card mb-6 bg-blue-50 border-2 border-blue-200">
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

      {/* Devices List */}
      {enrichedDevices.length === 0 ? (
        <div className="card text-center py-12">
          <Monitor className="mx-auto mb-4 text-gray-400" size={48} />
          <p className="text-gray-600 text-lg mb-4">No devices registered</p>
          <p className="text-gray-500 text-sm">Pair your first device above — capture works before that, too.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {enrichedDevices.map((device) => {
            const DeviceIcon = deviceIcons[device.device_type] || Monitor;
            
            return (
              <div key={device.id} className="card hover:shadow-lg transition-shadow">
                <div className="flex items-start justify-between mb-4">
                  <div className="flex items-start gap-4">
                    <div className={`w-14 h-14 rounded-lg flex items-center justify-center ${
                      device.recent_activity ? 'bg-green-100' : 'bg-gray-100'
                    }`}>
                      <DeviceIcon className={device.recent_activity ? 'text-green-600' : 'text-gray-600'} size={28} />
                    </div>
                    <div>
                      <h3 className="text-lg font-semibold text-gray-900">{device.name || 'Unnamed Device'}</h3>
                      <p className="text-sm text-gray-500 capitalize">{device.device_type || device.type || "unknown"}</p>
                      
                      {/* Status Badge */}
                      <div className="flex items-center gap-2 mt-2">
                        {device.recent_activity ? (
                          <span className="flex items-center gap-1 px-2 py-1 bg-green-100 text-green-700 rounded-full text-xs font-medium">
                            <Activity size={12} />
                            Active
                          </span>
                        ) : (
                          <span className="flex items-center gap-1 px-2 py-1 bg-gray-100 text-gray-600 rounded-full text-xs font-medium">
                            <AlertCircle size={12} />
                            Inactive
                          </span>
                        )}
                        
                        <span className="px-2 py-1 bg-blue-100 text-blue-700 rounded-full text-xs font-medium">
                          {device.collectors_count} {device.collectors_count === 1 ? 'Collector' : 'Collectors'}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Actions */}
                  <div className="flex gap-2">
                    <button
                      onClick={() => rotateKeyMutation.mutate(device.id)}
                      className="p-2 text-blue-600 hover:bg-blue-50 rounded-lg transition-colors"
                      title="Rotate API Key"
                    >
                      <RefreshCw size={18} />
                    </button>
                    <button
                      onClick={() => handleDeleteDevice(device.id)}
                      className="p-2 text-red-600 hover:bg-red-50 rounded-lg transition-colors"
                      title="Delete Device"
                    >
                      <Trash2 size={18} />
                    </button>
                  </div>
                </div>

                {/* Device Details */}
                <div className="border-t border-gray-200 pt-4 mt-4">
                  <div className="grid grid-cols-1 gap-2 text-sm">
                    <div className="flex justify-between">
                      <span className="text-gray-600">Device ID:</span>
                      <span className="text-gray-900 font-mono text-xs">{device.id}</span>
                    </div>
                    {device.last_cursor && (
                      <div className="flex justify-between">
                        <span className="text-gray-600">Last Sync:</span>
                        <span className="text-gray-900">{new Date(device.last_cursor).toLocaleString()}</span>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};

export default Devices;
