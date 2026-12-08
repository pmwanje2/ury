import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { useAuth } from '../../store/useAuth';
import { Sidebar } from './Sidebar';

vi.mock('../../store/useAuth');
vi.mock('./DayStatusCard', () => ({ DayStatusCard: () => null }));

function renderSidebar(roles: string[], user = 'tester@example.com') {
  vi.mocked(useAuth).mockReturnValue({
    user,
    roles,
    fullName: 'Test User',
    isLoading: false,
    error: null,
    isManager: roles.some(role => ['URY Manager', 'System Manager', 'Administrator'].includes(role)),
  });
  render(<MemoryRouter><Sidebar /></MemoryRouter>);
}

describe('Profitability sidebar link', () => {
  it('keeps Close Day available to URY Admin and hides Profitability', () => {
    renderSidebar(['URY Admin']);
    expect(screen.getByRole('link', { name: 'Close Day' })).toHaveAttribute('href', '/close-day');
    expect(screen.queryByRole('link', { name: 'Profitability' })).not.toBeInTheDocument();
  });

  it('links to Profitability for the built-in Administrator with no assigned roles', () => {
    renderSidebar([], 'Administrator');
    expect(screen.getByRole('link', { name: 'Profitability' })).toHaveAttribute('href', '/department-profitability');
  });

  it('links to Profitability when URY Admin also has URY Manager', () => {
    renderSidebar(['URY Admin', 'URY Manager']);
    expect(screen.getByRole('link', { name: 'Profitability' })).toHaveAttribute('href', '/department-profitability');
  });

  it.each(['URY Manager', 'System Manager', 'Administrator', 'Finance Manager', 'Chef'])(
    'links to the permitted profitability page for %s',
    role => {
      renderSidebar([role]);
      expect(screen.getByRole('link', { name: 'Profitability' })).toHaveAttribute('href', '/department-profitability');
    },
  );
});
