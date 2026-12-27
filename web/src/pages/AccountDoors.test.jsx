import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CreateAccount from './CreateAccount';
import RecoverAccount from './RecoverAccount';
import { authAPI } from '../services/api';
import { useAuth } from '../contexts/useAuth';
import { waitingWelcomeDrafts } from '../services/welcomeDraft';

vi.mock('../services/api', () => ({
  authAPI: { signupStatus: vi.fn() },
}));
vi.mock('../contexts/useAuth', () => ({ useAuth: vi.fn() }));
vi.mock('../services/welcomeDraft', () => ({
  waitingWelcomeDrafts: vi.fn(),
  describeDraft: () => 'your words',
}));

afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe('self-serve account doors (CX)', () => {
  it('create: waiting draft named, codes shown once, continue ingests', async () => {
    authAPI.signupStatus.mockResolvedValue({ signup_open: true });
    waitingWelcomeDrafts.mockResolvedValue([{ id: 'd1' }]);
    const register = vi.fn().mockResolvedValue({
      username: 'margaret',
      recovery_codes: ['ABCD-EFGH-JKMN', 'PQRS-TUVW-XYZ2'],
    });
    const completeWelcomeDrafts = vi.fn();
    useAuth.mockReturnValue({ register, completeWelcomeDrafts });

    render(<MemoryRouter><CreateAccount /></MemoryRouter>);
    expect(await screen.findByText(/waiting on this device/)).toBeTruthy();
    expect(screen.getByText(/helper[\s\S]*look away/)).toBeTruthy();
    expect(screen.getByText(/cannot email you a reset link/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/^Username$/),
      { target: { value: 'margaret' } });
    fireEvent.change(screen.getByLabelText(/^Password$/),
      { target: { value: 'correct horse battery' } });
    fireEvent.change(screen.getByLabelText(/Type the password again/),
      { target: { value: 'correct horse battery' } });
    fireEvent.click(screen.getByRole('button', { name: /Create my account/ }));

    expect(await screen.findByText(/Save these recovery codes/)).toBeTruthy();
    expect(screen.getByText('ABCD-EFGH-JKMN')).toBeTruthy();
    expect(screen.getByText(/shown only this\s+once/)).toBeTruthy();
    expect(screen.getByText(/saved thing will be added/)).toBeTruthy();

    // Continue is gated on actually saving the codes.
    const cont = screen.getByRole('button', { name: /Continue to my LifeLog/ });
    expect(cont.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I have saved these codes/));
    expect(cont.disabled).toBe(false);
    fireEvent.click(cont);
    expect(completeWelcomeDrafts).toHaveBeenCalledOnce();
  });

  it('create: closed signup says so plainly, no dead form', async () => {
    authAPI.signupStatus.mockResolvedValue({ signup_open: false });
    waitingWelcomeDrafts.mockResolvedValue([]);
    useAuth.mockReturnValue({ register: vi.fn(), completeWelcomeDrafts: vi.fn() });

    render(<MemoryRouter><CreateAccount /></MemoryRouter>);
    expect(await screen.findByText(/not open on this LifeLog/)).toBeTruthy();
    expect(screen.queryByLabelText(/^Password$/)).toBeNull();
    expect(screen.getByRole('link', { name: /already have an account/ })).toBeTruthy();
  });

  it('recover: no email fiction, honest lost-codes boundary', async () => {
    const recover = vi.fn().mockResolvedValue({ recovery_codes_remaining: 1 });
    useAuth.mockReturnValue({ recover });

    render(<MemoryRouter><RecoverAccount /></MemoryRouter>);
    expect(screen.getByText(/cannot email you a reset link/)).toBeTruthy();
    expect(screen.getByText(/Lost your codes too/)).toBeTruthy();
    expect(screen.getByText(/Only the person who runs this LifeLog/)).toBeTruthy();
    expect(screen.queryByLabelText(/email/i)).toBeNull();

    fireEvent.change(screen.getByLabelText(/^Username$/),
      { target: { value: 'margaret' } });
    fireEvent.change(screen.getByLabelText(/One recovery code/),
      { target: { value: 'abcd efgh jkmn' } });
    fireEvent.change(screen.getByLabelText(/^New password$/),
      { target: { value: 'a brand new passphrase' } });
    fireEvent.change(screen.getByLabelText(/Type the new password again/),
      { target: { value: 'a brand new passphrase' } });
    fireEvent.click(screen.getByRole('button', { name: /Set my new password/ }));

    expect(await screen.findByText(/Your new password is set/)).toBeTruthy();
    expect(screen.getByText(/1 recovery code left/)).toBeTruthy();
    expect(screen.getByText(/Make a fresh set soon/)).toBeTruthy();
    expect(recover).toHaveBeenCalledWith(
      'margaret', 'abcd efgh jkmn', 'a brand new passphrase');
  });
});
