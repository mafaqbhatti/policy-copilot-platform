import { ARCHITECTURE_LAYERS, REPO_URL } from '../data/layers';

export function ArchitectureScreen() {
  return (
    <div className="stack" style={{ gap: '20px' }}>
      <div className="screen-header" style={{ marginBottom: 0 }}>
        <div>
          <h1>12-layer architecture</h1>
          <p className="screen-sub">
            Every layer lives behind a typed interface with a development adapter, a production
            adapter, automated tests, and an honest verification record.
          </p>
        </div>
        <a
          href={`${REPO_URL}/blob/main/docs/VERIFICATION.md`}
          target="_blank"
          rel="noreferrer"
          className="btn btn-sm"
        >
          Open VERIFICATION.md
        </a>
      </div>

      <section className="panel" aria-label="12 production layers">
        <div className="table-wrap">
          <table className="ledger-table">
            <thead>
              <tr>
                <th>Layer</th>
                <th>Responsibility</th>
                <th>Dev vs production adapter</th>
                <th>Code &amp; tests</th>
                <th>Verification status</th>
              </tr>
            </thead>
            <tbody>
              {ARCHITECTURE_LAYERS.map((layer) => (
                <tr key={layer.number}>
                  <td>
                    <strong>
                      {layer.number} {layer.name}
                    </strong>
                  </td>
                  <td>{layer.responsibility}</td>
                  <td>
                    <div>
                      <span className="muted">Dev:</span> {layer.devAdapter}
                    </div>
                    <div>
                      <span className="muted">Prod:</span> {layer.prodAdapter}
                    </div>
                  </td>
                  <td>
                    <div className="stack" style={{ gap: '4px' }}>
                      <a
                        href={`${REPO_URL}/blob/main/${layer.codePath}`}
                        target="_blank"
                        rel="noreferrer"
                        className="mono"
                      >
                        {layer.codePath}
                      </a>
                      <a
                        href={`${REPO_URL}/blob/main/${layer.testPath}`}
                        target="_blank"
                        rel="noreferrer"
                        className="mono"
                      >
                        {layer.testPath}
                      </a>
                    </div>
                  </td>
                  <td>
                    <div className="stack" style={{ gap: '4px' }}>
                      <span
                        className={`tag ${
                          layer.status === 'VERIFIED'
                            ? 'tag-signal'
                            : layer.status === 'UNVERIFIED_LIVE'
                              ? 'tag-crimson'
                              : ''
                        }`}
                      >
                        {layer.status === 'VERIFIED'
                          ? 'Verified'
                          : layer.status === 'PARTIAL'
                            ? 'Verified locally; live pending'
                            : 'Unverified live'}
                      </span>
                      <a
                        href={`${REPO_URL}/blob/main/docs/VERIFICATION.md`}
                        target="_blank"
                        rel="noreferrer"
                        style={{ fontSize: '0.8125rem' }}
                      >
                        {layer.verificationRow}
                      </a>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
