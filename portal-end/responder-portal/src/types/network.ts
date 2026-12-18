export interface NetworkNode {
  id: string
  name: string
  status: 'ONLINE' | 'OFFLINE'
  rerouted?: boolean
}

/** Schematic node shape used by node detail panels and legacy map views. */
export interface MapNode {
  id: string
  name: string
  label: string
  role: 'Access node' | 'Relay' | 'Gateway'
  x: number
  y: number
  connections: string[]
}
