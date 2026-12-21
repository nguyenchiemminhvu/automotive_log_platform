import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import licenseText from '../../LICENSE?raw';
import './styles.css';

const license = document.querySelector<HTMLDialogElement>('#project-license')!;
license.querySelector('pre')!.textContent = licenseText;
document.getElementById('show-license')!.addEventListener('click', () => license.showModal());

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
